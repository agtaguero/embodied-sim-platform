"""Read-only historical RoboCasa v2 evidence and cancellation of residual jobs."""
from __future__ import annotations

from copy import deepcopy
import io as binary_io
import json
import os
from pathlib import Path
import re
import signal
import stat
import threading
import time

from fastapi import HTTPException

from ..evaluation_protocols import digest
from local_platform.benchmarks.context import frozen_context
from . import io
from .artifacts import EpisodeArtifacts, _constant, _encode, _object
from .contract import PROFILES
from .ledger import RoboCasaLedger
from .policy import binding_identity, decode_observation

TERMINAL = {"succeeded", "failed", "cancelled"}
DISCLOSURE = {"reference_pipeline_conformance": "NOT_VERIFIED", "official_score_available": False}


def encode(value):
    return _encode(value, 16 * 1024**2).decode("utf-8")


def _ordinary_path(path, *, directory=False):
    path = Path(path)
    if (not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents))
            or path.resolve(strict=True) != path):
        raise ValueError("Evidence paths must be canonical without symlinks")
    mode = path.stat().st_mode
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise ValueError("Expected an ordinary evidence file/directory")
    return path


def _read(path, maximum=4 * 1024**2):
    with _ordinary_path(path).open("rb") as source:
        raw = source.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("Evidence exceeds its byte limit")
    value = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
    _encode(value, maximum)
    return value


def _store(root):
    # Historical reads must never recreate a missing evidence directory.
    return EpisodeArtifacts(_ordinary_path(root, directory=True))


def _conflict(exc):
    return HTTPException(409, "RoboCasa 冻结证据或执行身份校验失败：" + str(getattr(exc, "detail", exc))[:1800])


class RoboCasaExecutionService:
    def __init__(self, manager, plans, registry):
        self.manager, self.store, self.plans, self.registry = manager, manager.store, plans, registry
        self.directory = _ordinary_path(manager.directory.absolute(), directory=True) / "robocasa-executions"
        EpisodeArtifacts(self.directory)
        with self.store.lock:
            databases = self.store.db.execute("PRAGMA database_list").fetchall()
        self.database = _ordinary_path(Path(next(row[2] for row in databases if row[1] == "main")))
        self.ledger = RoboCasaLedger(self.database)
        self.lock = threading.RLock()
        with self.store.lock, self.store.db:
            self.store.db.executescript("""
                CREATE TABLE IF NOT EXISTS robocasa_executions (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL, sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robocasa_execution_keys (
                    key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, execution_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robocasa_stream_runs (
                    run_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, stream_id TEXT NOT NULL,
                    created_at TEXT NOT NULL, request TEXT NOT NULL, status TEXT NOT NULL,
                    error TEXT, run_deleted INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS robocasa_stream_history ON robocasa_stream_runs(stream_id,created_at);
                CREATE TRIGGER IF NOT EXISTS robocasa_run_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='robocasa_native_stream'
                BEGIN UPDATE robocasa_stream_runs SET status=NEW.status,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id; END;
                CREATE TRIGGER IF NOT EXISTS robocasa_run_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='robocasa_native_stream'
                BEGIN UPDATE robocasa_stream_runs SET run_deleted=1 WHERE run_id=OLD.id; END;
            """)

    @staticmethod
    def _page(offset, limit):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "分页范围无效")

    def options(self, *, offset=0, limit=50):
        self._page(offset, limit)
        page = self.plans.list(offset=offset, limit=limit)
        items = [{"id": item["id"], "name": item["name"], "protocol_id": item["plan"]["protocol"]["id"],
                  "plan_sha256": item["plan"]["sha256"], "archived": item["archived"],
                  "executable": False}
                 for item in page["items"]]
        models = self.registry.catalog()
        if "items" not in models:
            configured = models.get("status") in {"READY", "VALIDATING"}
            try:
                config = self.registry._config()
                configured = all(Path(config[key]).exists() for key in
                                 ("binding_path", "native_python", "model_python", "native_source"))
            except (AttributeError, OSError, ValueError, TypeError, KeyError):
                pass
            reasons = [models["error"]] if models.get("error") else []
            models = {"items": [{**models, "reasons": reasons,
                                 "can_validate": configured and models.get("status") != "VALIDATING"}],
                      "configured": configured, "reasons": reasons}
        return {"protocol_ids": list(PROFILES), "execution_profile": io.PROFILE,
                "plans": {**page, "items": items}, "models": models,
                "capacity": self.manager.compute_lock.snapshot(), **DISCLOSURE}


    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute("SELECT document,sha256 FROM robocasa_executions WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "RoboCasa 执行不存在")
        try:
            value = json.loads(row["document"], object_pairs_hook=_object, parse_constant=_constant)
            if (digest(value) != row["sha256"] or value["id"] != identifier
                    or re.fullmatch(r"rce-[0-9a-f]{32}", identifier) is None):
                raise ValueError("Execution definition changed")
            return value
        except (ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc

    def _bundle(self, value):
        try:
            files = _store(self.directory / value["id"])
            documents = {}
            for role, filename in (("plan", "plan.json"), ("model", "model-binding.json"), ("runtime", "runtime.json")):
                ref = value[role + "_reference"]
                if ref["path"] != filename:
                    raise ValueError("Frozen reference has an unexpected role/path")
                documents[role] = files.read_json(ref)
            if (documents["plan"]["sha256"] != value["plan_sha256"]
                    or documents["runtime"]["sha256"] != value["runtime_sha256"]
                    or binding_identity(documents["model"]) != value["model_binding"]["identity_sha256"]):
                raise ValueError("Frozen document identity differs")
            frozen_context(value, documents["plan"])
            return documents
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc


    @staticmethod
    def _stream(value, stream_id):
        stream = next((item for item in value["streams"] if item["stream_id"] == stream_id), None)
        if stream is None or re.fullmatch(r"rca-[0-9a-f]{64}", stream_id) is None:
            raise HTTPException(404, "种子流不属于该冻结执行")
        return stream

    def _latest(self, stream_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robocasa_stream_runs WHERE stream_id=? ORDER BY rowid DESC LIMIT 1",
                                        (stream_id,)).fetchone()
        return dict(row) if row else None

    def _active(self, latest):
        if latest is None:
            return False
        with self.manager.proc_lock:
            return latest["status"] not in TERMINAL or any(latest["run_id"] in getattr(self.manager, name, {}) for name in
                ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup"))

    def _counts(self, stream):
        try:
            with self.ledger._connection() as db:
                bound = db.execute("SELECT 1 FROM robocasa_streams WHERE id=?", (stream["stream_id"],)).fetchone()
            if bound is None:
                # A create interrupted between definition and binding remains readable;
                # historical reads leave it unbound and perform no writes.
                state = {"cursor": 0, "status": "unbound", "sequence": 0, "epoch": 0, "active_attempt": None}
                return state, {"scored": 0, "success": 0, "failure": 0, "interrupted": 0,
                               "unexecuted": stream["requested_cases"], "official_unexecuted": stream["official_denominator"]}
            state = self.ledger.context(stream["stream_id"])
            success = 0
            for offset in range(0, state["cursor"], 100):
                success += sum(attempt["success"] for attempt in self.ledger.completed(stream["stream_id"], offset=offset))
            with self.ledger._connection() as db:
                interrupted = db.execute("SELECT COUNT(*) FROM robocasa_attempts WHERE stream_id=? AND completed=0 "
                                         "AND json_extract(document,'$.outcome') IS NOT NULL",
                                         (stream["stream_id"],)).fetchone()[0]
            if state["cursor"] > stream["requested_cases"]:
                raise ValueError("Ledger cursor exceeds the frozen denominator")
            return state, {"scored": state["cursor"], "success": success, "failure": state["cursor"] - success,
                           "interrupted": interrupted, "unexecuted": stream["requested_cases"] - state["cursor"],
                           "official_unexecuted": stream["official_denominator"] - state["cursor"]}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc

    def get(self, identifier):
        value = self._load(identifier)
        self._bundle(value)
        reasons = []
        streams = []
        for frozen in value["streams"]:
            state, counts = self._counts(frozen)
            latest = self._latest(frozen["stream_id"])
            active = self._active(latest)
            stopped = latest is not None or state["sequence"] > 0
            status = (latest["status"].upper() if active else "COMPLETE" if counts["unexecuted"] == 0
                      else "BLOCKED" if reasons else "STOPPED" if stopped else "READY")
            compact = {key: deepcopy(state[key]) for key in ("cursor", "status", "sequence", "epoch")}
            compact["active_attempt_id"] = (state["active_attempt"] or {}).get("attempt_id")
            streams.append({**frozen, **counts, "status": status, "state": compact,
                "run_id": latest["run_id"] if latest else None, "reasons": reasons + ([latest["error"]] if latest and latest["error"] else []),
                "budget": json.loads(latest["request"]) if latest else None,
                "can_execute": False,
                "can_resume": False,
                "can_cancel": active and latest["status"] not in TERMINAL})
        public = {key: value[key] for key in ("id", "name", "created_at", "plan_id", "model_id", "model_name", "protocol_id",
                                             "classification", "requested_cases", "official_denominator", "capture")}
        public["benchmark_context"] = deepcopy(value.get("benchmark_context"))
        public.update(streams=streams, reasons=reasons, retired=True, can_execute=False, can_resume=False, **DISCLOSURE)
        for key in ("scored", "success", "failure", "interrupted", "unexecuted", "official_unexecuted"):
            public[key] = sum(stream[key] for stream in streams)
        public["status"] = ("COMPLETE" if all(item["status"] == "COMPLETE" for item in streams)
                            else "RUNNING" if any(item["can_cancel"] for item in streams)
                            else "BLOCKED" if reasons else "INCOMPLETE")
        return public

    def list(self, *, offset=0, limit=50):
        self._page(offset, limit)
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM robocasa_executions").fetchone()[0]
            ids = [row[0] for row in self.store.db.execute(
                "SELECT id FROM robocasa_executions ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (limit, offset))]
        items = []
        for identifier in ids:
            value = self.get(identifier)
            value.pop("streams")
            items.append(value)
        return {"items": items, "total": total, "offset": offset, "limit": limit}


    def cancel(self, identifier, stream_id):
        self._stream(self._load(identifier), stream_id)
        latest = self._latest(stream_id)
        if latest and latest["status"] not in TERMINAL:
            self.manager.cancel(latest["run_id"])
        return self.get(identifier)


    def _run_record(self, run_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robocasa_stream_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None or re.fullmatch(r"[0-9a-f]{16}", run_id) is None:
            raise HTTPException(404, "RoboCasa 队列运行不存在")
        return dict(row)

    def assert_stopped(self, run_id):
        """Keep the lease registered until native group, policy groups and gates exit."""
        from local_platform.native.processes import reap_owned_processes
        from local_platform.native.processes import _live_group
        record = self._run_record(run_id)
        path = self.manager.directory / "runs" / run_id / "processes.json"
        with self.manager.proc_lock:
            process = self.manager.processes.get(run_id)
        if process is not None:
            self.manager.terminate(process)
        if path.exists() or path.is_symlink():
            registry = _read(path, 64 * 1024)
            for key, expected in (("schema", "robotwin-owned-processes.v1"), ("owner_id", run_id),
                                  ("execution_id", record["execution_id"]), ("stream_id", record["stream_id"])):
                if registry.get(key) != expected:
                    raise RuntimeError("Process registry differs from owned " + key)
            identity = registry["worker_identity"]
            if identity["pid"] != identity["pgrp"] or identity["pid"] != identity["session"]:
                raise RuntimeError("Native worker did not own a separate session")
            if process is not None and identity["pid"] != process.pid:
                raise RuntimeError("Native worker registry differs from the owned process")
            if process is None:
                # A restarted controller has no Popen; PID/start/boot/session must still match.
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    if not _live_group(identity):
                        break
                    try:
                        os.killpg(identity["pgrp"], sig)
                    except ProcessLookupError:
                        pass
                    deadline = time.monotonic() + 5
                    while _live_group(identity) and time.monotonic() < deadline:
                        time.sleep(.05)
                if _live_group(identity):
                    raise RuntimeError("Native worker group is still alive")
            reap_owned_processes(path)
        with self.manager.proc_lock:
            if self.manager.processes.get(run_id) is process:
                self.manager.processes.pop(run_id, None)


    def attempts(self, identifier, stream_id, *, offset=0, limit=25):
        self._page(offset, limit)
        value = self._load(identifier)
        self._stream(value, stream_id)
        self._bundle(value)
        try:
            rows = self.ledger.attempts(stream_id, offset=offset, limit=limit)
            with self.ledger._connection() as db:
                total = db.execute("SELECT COUNT(*) FROM robocasa_attempts WHERE stream_id=?", (stream_id,)).fetchone()[0]
            items = [{key: row[key] for key in ("attempt_id", "case_id", "case_index", "owner_id", "status", "completed", "outcome", "steps", "success")}
                     | {"error": row["metadata"].get("error")} for row in rows]
            return {"items": items, "total": total, "offset": offset, "limit": limit, **DISCLOSURE}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc

    def _attempt(self, identifier, stream_id, attempt_id):
        value = self._load(identifier)
        self._stream(value, stream_id)
        self._bundle(value)
        if not isinstance(attempt_id, str) or not 1 <= len(attempt_id) <= 240:
            raise HTTPException(422, "尝试编号无效")
        with self.ledger._connection() as db:
            attempt = self.ledger._attempt(db, stream_id, attempt_id)
        if attempt is None:
            raise HTTPException(404, "案例尝试不存在")
        return attempt

    def _evidence(self, identifier, stream_id, attempt_id):
        attempt = self._attempt(identifier, stream_id, attempt_id)
        refs = {item["path"]: item for item in attempt["references"]}
        roles = attempt["metadata"].get("roles", {})
        permitted = {"initial", "trajectory", "final", "initial_observation", "final_observation", "media"}
        if (not isinstance(roles, dict) or set(roles) - permitted or len(refs) != len(attempt["references"])
                or set(roles.values()) != set(refs)
                or attempt["completed"] and not {"initial", "trajectory", "final"} <= set(roles)):
            raise ValueError("Attempt evidence roles are incomplete or ambiguous")
        store = _store(self.directory / "streams" / stream_id) if refs else None
        documents, trace = {}, {"records": 0, "first": None, "last": None}
        for role, path in roles.items():
            if path != f"{stream_id}/{attempt_id}/{role}.json" and not (role == "trajectory" and path == f"{stream_id}/{attempt_id}/trajectory.jsonl"):
                raise ValueError("Evidence reference does not belong to its case attempt")
            if role == "trajectory":
                for row in store.iterate_jsonl(refs[path]):
                    trace["records"] += 1
                    if trace["first"] is None:
                        trace["first"] = row
                    trace["last"] = row
            else:
                document = store.read_json(refs[path])
                if role in {"initial", "final"}:
                    if document.get("case_id") != attempt["case_id"] or document.get("attempt_id") != attempt_id:
                        raise ValueError("Boundary evidence belongs to another case attempt")
                elif role != "media":
                    document = io.summary(decode_observation(document))
                documents[role] = document
        if attempt["completed"] and (trace["records"] != attempt["steps"]
                or any(documents["final"].get(key) != attempt[key] for key in ("steps", "success", "outcome"))):
            raise ValueError("Trajectory/boundary outcome differs from the durable attempt")
        return attempt, documents, trace, refs, roles

    def attempt(self, identifier, stream_id, attempt_id):
        try:
            attempt, documents, trace, refs, roles = self._evidence(identifier, stream_id, attempt_id)
            media = [{"phase": phase, "camera": camera, "name": phase + "_" + camera,
                      "url": f"/api/robocasa-executions/{identifier}/streams/{stream_id}/attempts/{attempt_id}/images/{phase}/{camera}"}
                     for phase in ("initial", "final") if phase + "_observation" in roles for camera in io.CAMERAS]
            return {"attempt": attempt, "initial": self._boundary_summary(documents.get("initial")),
                    "final": self._boundary_summary(documents.get("final")),
                    "observations": {key: val for key, val in documents.items() if key.endswith("_observation")},
                    "trajectory": trace, "media": media, **DISCLOSURE}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc

    @staticmethod
    def _boundary_summary(document):
        if document is None:
            return None
        native = document.get("native", {})
        summary = {key: deepcopy(native[key]) for key in ("schema", "identity_sha256", "seed", "reset_count",
            "constructor_reset_count", "initialize_numpy", "episode_reset_count", "steps", "native_timestep",
            "simulation_time", "ep_meta_sha256", "xml_sha256", "sim_state_sha256", "rng_sha256") if key in native}
        state = native.get("sim_state", [])
        if isinstance(state, list):
            summary.update(sim_state_length=len(state), sim_state_preview=state[:16])
        return {key: deepcopy(document[key]) for key in ("schema", "case_id", "attempt_id", "policy_before",
            "policy_after", "steps", "success", "outcome") if key in document} | {"native": summary}

    def image(self, identifier, stream_id, attempt_id, phase, camera):
        if phase not in {"initial", "final"} or camera not in io.CAMERAS:
            raise HTTPException(404, "原生相机快照不存在")
        try:
            _, _, _, refs, roles = self._evidence(identifier, stream_id, attempt_id)
            role = phase + "_observation"
            if role not in roles:
                raise HTTPException(404, "该尝试未捕获原生相机快照")
            value = _store(self.directory / "streams" / stream_id).read_json(refs[roles[role]])
            observation = decode_observation(value)
            from PIL import Image
            output = binary_io.BytesIO()
            Image.fromarray(observation["images"][camera]).save(output, format="PNG")
            return output.getvalue()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _conflict(exc) from exc
