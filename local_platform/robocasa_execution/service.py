"""Frozen RoboCasa seed streams on the existing durable run queue and capacity lease.

GETs read bounded persisted evidence only. Explicit preparation may inspect native
metadata, but only the owned worker constructs engines and loads the qualified
policy. A successful bounded invocation is not an official benchmark score.
"""
from __future__ import annotations

from copy import deepcopy
import io as binary_io
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import threading
import time
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest, verify_plan
from ..benchmark_context import benchmark_context, frozen_context
from ..model_control import now
from . import io
from .artifacts import EpisodeArtifacts, _constant, _encode, _object
from .contract import PROFILES, execution_contract
from .ledger import RoboCasaLedger
from .models import ExecutionCreate, RunBudget
from .policy import binding_identity, decode_observation
from .runner import _validate_runtime

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "robocasa_native_stream"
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
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, OSError, RuntimeError):
            ffmpeg = os.environ.get("SIM_PLATFORM_FFMPEG", "")  # Worker records capture failure independently.
        self.ffmpeg = ffmpeg if Path(ffmpeg).is_absolute() else ""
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
                  "executable": item["plan"]["protocol"]["id"] in PROFILES and not item["archived"]}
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

    def _probe(self, binding, contract):
        name = "probe-" + uuid.uuid4().hex
        output, log = self.directory / (name + ".json"), self.directory / (name + ".log")
        command = [binding["native_python"], "-m", "local_platform.robocasa_execution.probe",
                   "--source", binding["native_source"], "--split", contract["split"], "--output", str(output)]
        for task in dict.fromkeys(case["task_id"] for case in contract["cases"]):
            command.extend(("--task", task))
        try:
            with log.open("xb") as stream:
                result = subprocess.run(command, cwd=ROOT,
                    env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
                    stdout=stream, stderr=subprocess.STDOUT, timeout=120, check=False)
            if result.returncode:
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 4096))
                    detail = stream.read(4096).decode("utf-8", "replace")
                raise ValueError("Native metadata probe failed: " + detail)
            runtime = _read(output, 16 * 1024**2)
            if runtime.get("identity_scope") != "preconstruction":
                raise ValueError("Native preview must use preconstruction metadata")
            _validate_runtime(runtime, runtime["sha256"], contract["cases"], contract["split"])
            return runtime
        finally:
            output.unlink(missing_ok=True)
            log.unlink(missing_ok=True)

    def _build(self, payload):
        payload = ExecutionCreate.model_validate(payload).model_dump()
        record = self.plans.get(payload["plan_id"], full=True)
        plan, reasons = record["plan"], []
        verify_plan(plan)
        if record["archived"]:
            reasons.append("已归档计划不可执行")
        if plan["protocol"]["id"] not in PROFILES:
            reasons.append("需要当前 RoboCasa v2 顺序流计划，历史协议不会自动转换")
        if any(record["binding"][key] != "current" for key in ("catalog_status", "planner_status")):
            reasons.append("冻结计划的目录或计划实现已变化")
        if not 1 <= plan["requested_cases"] <= 2500:
            reasons.append("单次冻结执行需要 1–2500 个原始案例")
        model = self.registry.model(payload["model_id"])
        if model.get("execution_profile") != io.PROFILE or model.get("algorithm") != "pi05-libero":
            reasons.append("需要现有 pi05-libero 算法的 RoboCasa PandaOmron 执行身份")
        fixed = contract = runtime = None
        try:
            fixed = self.registry.binding(payload["model_id"])
        except (HTTPException, OSError, ValueError) as exc:
            reasons.append(str(getattr(exc, "detail", exc)))
        if not reasons:
            try:
                contract = execution_contract(plan)
                runtime = self._probe(fixed, contract)
                _validate_runtime(runtime, runtime["sha256"], contract["cases"], contract["split"])
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                reasons.append("原生顺序执行条件未满足：" + str(exc)[:1500])
        seeds = sorted({case["eval_seed"] for case in plan["cases"]})
        task_count = len({case["task_id"] for case in plan["cases"]})
        streams = [{"eval_seed": seed, "task_count": task_count,
                    "requested_cases": sum(case["eval_seed"] == seed for case in plan["cases"]),
                    "official_denominator": task_count * 50} for seed in seeds]
        return {"request": payload, "plan_id": record["id"], "plan_name": record["name"],
                "model_id": model["id"], "model_name": model["name"], "protocol_id": plan["protocol"]["id"],
                "classification": plan["classification"], "requested_cases": plan["requested_cases"],
                "official_denominator": task_count * 50 * len(seeds), "streams": streams,
                "ready": not reasons, "reasons": list(dict.fromkeys(reasons)),
                "plan": plan, "contract": contract, "model_binding": fixed, "runtime": runtime,
                "benchmark_context": benchmark_context(plan, fixed) if fixed is not None and plan["protocol"]["id"] in PROFILES else None}

    def preview(self, payload):
        value = self._build(payload)
        public = {key: deepcopy(val) for key, val in value.items()
                  if key not in {"request", "plan", "contract", "model_binding", "runtime"}}
        for stream in public["streams"]:
            stream.update(scored=0, success=0, failure=0, interrupted=0, unexecuted=stream["requested_cases"],
                          status="READY" if value["ready"] else "BLOCKED")
        return {**public, **DISCLOSURE}

    def create(self, payload, key=None, *, _prepared=None):
        payload = ExecutionCreate.model_validate(payload).model_dump()
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 240):
            raise HTTPException(422, "幂等键长度无效")
        with self.lock:
            if key:
                with self.store.lock:
                    old = self.store.db.execute("SELECT * FROM robocasa_execution_keys WHERE key=?", (key,)).fetchone()
                if old:
                    if old["request_sha256"] != digest(payload):
                        raise HTTPException(409, "幂等键已用于不同请求")
                    return self.get(old["execution_id"])
            built = self._build(payload) if _prepared is None else _prepared
            if not built["ready"]:
                raise HTTPException(409, built["reasons"])
            identifier = "rce-" + uuid.uuid4().hex
            files = EpisodeArtifacts(self.directory / identifier)
            refs = {"plan_reference": files.write_json("plan.json", built["plan"]),
                    "model_reference": files.write_json("model-binding.json", built["model_binding"]["binding"]),
                    "runtime_reference": files.write_json("runtime.json", built["runtime"])}
            value = {key: deepcopy(built[key]) for key in ("plan_id", "plan_name", "model_id", "model_name", "protocol_id",
                     "classification", "requested_cases", "official_denominator", "streams", "model_binding", "benchmark_context")}
            value["model_binding"].pop("binding")
            value.update(id=identifier, name=payload["name"] or built["plan_name"], created_at=now(),
                         plan_sha256=built["plan"]["sha256"], runtime_sha256=built["runtime"]["sha256"],
                         contract_sha256=built["contract"]["sha256"], capture=payload["capture"], **refs)
            for stream in value["streams"]:
                stream["stream_id"] = "rca-" + digest([identifier, stream["eval_seed"]])
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO robocasa_executions VALUES(?,?,?,?)",
                                      (identifier, value["created_at"], encode(value), digest(value)))
                if key:
                    self.store.db.execute("INSERT INTO robocasa_execution_keys VALUES(?,?,?)", (key, digest(payload), identifier))
            self._bind_streams(value, built["contract"])
            return self.get(identifier)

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

    def _verify(self, value, *, probe=False):
        documents = self._bundle(value)
        try:
            verify_plan(documents["plan"])
            source = self.plans.get(value["plan_id"], full=True)
            if source["archived"]:
                raise ValueError("来源计划已归档，不可启动或恢复")
            if (any(source.get("binding", {}).get(key) != "current" for key in ("catalog_status", "planner_status"))
                    or source["plan"] != documents["plan"]):
                raise ValueError("来源计划的固定协议、规划器或案例身份已变化；请重新检查方案")
            contract = execution_contract(documents["plan"])
            if contract["sha256"] != value["contract_sha256"]:
                raise ValueError("Frozen ordered contract changed")
            current = self.registry.binding(value["model_id"])
            for key in ("model_id", "identity_sha256", "qualification_sha256", "native_python", "model_python", "native_source"):
                if current.get(key) != value["model_binding"].get(key):
                    raise ValueError("Frozen model qualification changed: " + key)
            if current["binding"] != documents["model"]:
                raise ValueError("Frozen model bytes differ from current qualification")
            _validate_runtime(documents["runtime"], value["runtime_sha256"], contract["cases"], contract["split"])
            if probe and self._probe(current, contract) != documents["runtime"]:
                raise ValueError("Current native runtime metadata differs from the frozen identity")
            return documents, contract
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            raise _conflict(exc) from exc

    def _bind_streams(self, value, contract):
        for stream in value["streams"]:
            identifier = self.ledger.bind(execution_id=value["id"], seed=stream["eval_seed"], contract=contract,
                model_sha256=value["model_binding"]["identity_sha256"], runtime_sha256=value["runtime_sha256"])
            if identifier != stream["stream_id"]:
                raise HTTPException(409, "顺序流身份不符")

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
                # an explicit enqueue finishes binding, while GET performs no writes.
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
        try:
            self.registry.model(value["model_id"], require_ready=True)
        except (HTTPException, OSError, ValueError) as exc:
            reasons.append(str(getattr(exc, "detail", exc)))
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
                "can_execute": not active and not stopped and counts["unexecuted"] > 0 and not reasons,
                "can_resume": not active and stopped and counts["unexecuted"] > 0 and not reasons,
                "can_cancel": active and latest["status"] not in TERMINAL})
        public = {key: value[key] for key in ("id", "name", "created_at", "plan_id", "model_id", "model_name", "protocol_id",
                                             "classification", "requested_cases", "official_denominator", "capture")}
        public["benchmark_context"] = deepcopy(value.get("benchmark_context"))
        public.update(streams=streams, reasons=reasons, **DISCLOSURE)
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

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None):
        budget = RunBudget.model_validate(budget).model_dump()
        if type(resume) is not bool:
            raise HTTPException(422, "恢复必须显式指定")
        with self.lock, self.manager.proc_lock:
            value = self._load(identifier)
            if _preflight is not None:
                _preflight.check(value)
            stream = self._stream(value, stream_id)
            latest = self._latest(stream_id)
            if self._active(latest):
                raise HTTPException(409, "原 worker 仍在执行或清理，不能恢复")
            if latest:
                if not resume:
                    raise HTTPException(409, "已有运行记录，必须显式恢复")
                self.assert_stopped(latest["run_id"])
            _, contract = self._verify(value) if _preflight is None else _preflight.verification
            self._bind_streams(value, contract)
            state = self.ledger.context(stream_id)
            if state["sequence"] and not resume:
                raise HTTPException(409, "已有尝试或中断，必须显式恢复")
            if state["cursor"] == stream["requested_cases"]:
                return self.get(identifier)
            run_id = uuid.uuid4().hex[:16]
            cases = [case for case in contract["cases"] if case["eval_seed"] == stream["eval_seed"]]
            run = {"id": run_id, "status": "queued", "created_at": now(), "source_kind": SOURCE,
                "robocasa_execution_id": identifier, "robocasa_stream_id": stream_id, "benchmark_id": "robocasa",
                "backend_id": "mujoco", "task_id": cases[state["cursor"]]["task_id"], "model_id": value["model_id"],
                "purpose": "model_evaluation", "policy_id": "registered", "episodes": stream["requested_cases"],
                "seed": stream["eval_seed"], "max_steps": max(case["max_steps"] for case in cases),
                "max_wall_seconds": budget["wall_seconds"], "capture_mode": "video" if value["capture"] else "none",
                "execution_binding": {"robocasa_definition_sha256": digest(value), "runtime_sha256": value["runtime_sha256"],
                                      "model_sha256": value["model_binding"]["identity_sha256"]},
                "_robocasa_budget": budget, "_robocasa_resume": resume}
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run_id, "queued", run["created_at"], encode(run)))
                self.store.db.execute("INSERT INTO robocasa_stream_runs(run_id,execution_id,stream_id,created_at,request,status) VALUES(?,?,?,?,?,?)",
                                      (run_id, identifier, stream_id, run["created_at"], encode(budget), "queued"))
            self.store.log(run_id, "RoboCasa 种子流进入串行队列；保留原始案例、失败及未执行分母。")
            self.manager.queue.put(run_id)
            return self.get(identifier)

    def cancel(self, identifier, stream_id):
        self._stream(self._load(identifier), stream_id)
        latest = self._latest(stream_id)
        if latest and latest["status"] not in TERMINAL:
            self.manager.cancel(latest["run_id"])
        return self.get(identifier)

    def prepare_run(self, run_id):
        run = self.store.get(run_id, private=True)
        value = self._load(run["robocasa_execution_id"])
        self._stream(value, run["robocasa_stream_id"])
        if run["execution_binding"]["robocasa_definition_sha256"] != digest(value):
            raise HTTPException(409, "队列运行与冻结定义不符")
        self._verify(value, probe=True)

    def _run_record(self, run_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robocasa_stream_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None or re.fullmatch(r"[0-9a-f]{16}", run_id) is None:
            raise HTTPException(404, "RoboCasa 队列运行不存在")
        return dict(row)

    def assert_stopped(self, run_id):
        """Keep the lease registered until native group, policy groups and gates exit."""
        from .worker import reap_owned_processes
        from ..robotwin_execution.worker import _live_group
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

    def execute_environment(self, run_id):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued":
            return
        value = self._load(run["robocasa_execution_id"])
        stream = self._stream(value, run["robocasa_stream_id"])
        if run["execution_binding"]["robocasa_definition_sha256"] != digest(value):
            raise RuntimeError("Queued execution definition changed")
        documents, _ = self._verify(value)
        folder = self.manager.directory / "runs" / run_id
        files = EpisodeArtifacts(folder)
        artifacts = EpisodeArtifacts(self.directory / "streams" / stream["stream_id"])
        budget = RunBudget.model_validate(run["_robocasa_budget"]).model_dump()
        before = self.ledger.context(stream["stream_id"])["cursor"]
        request = {"schema": "robocasa-stream-request.v1", "execution_id": value["id"], "owner_id": run_id,
            "plan": documents["plan"], "seed": stream["eval_seed"], "stream_id": stream["stream_id"],
            "ledger_path": str(self.database), "artifact_root": str(artifacts.root), "run_output": str(files.root),
            "runtime_binding": documents["runtime"],
            "model_binding_path": str(self.directory / value["id"] / value["model_reference"]["path"]),
            "model_sha256": value["model_binding"]["identity_sha256"], "model_python": value["model_binding"]["model_python"],
            "resume": run["_robocasa_resume"], "capture": value["capture"],
            "lease_fds": list(self.manager.execution_fds(run_id)), "max_wall_seconds": budget["wall_seconds"],
            "max_actions": budget["action_budget"], "max_new_cases": budget["case_budget"]}
        files.write_json("request-private.json", request)
        files.write_json("spec.json", {key: run[key] for key in ("source_kind", "robocasa_execution_id", "robocasa_stream_id", "model_id")})
        process, timed_out = None, False
        with (folder / "worker.log").open("xb") as log:
            try:
                with self.manager.proc_lock:
                    if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                        return
                    self.store.update(run_id, status="running", started_at=now())
                    process = subprocess.Popen([value["model_binding"]["native_python"], "-u", "-m", "local_platform.robocasa_execution.worker",
                        "--request", str(folder / "request-private.json"), "--parent-pid", str(os.getpid())], cwd=ROOT,
                        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "SIM_PLATFORM_FFMPEG": self.ffmpeg}, stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True, pass_fds=tuple(request["lease_fds"]))
                    self.manager.processes[run_id] = process
                deadline = time.monotonic() + budget["wall_seconds"]
                while process.poll() is None:
                    if self.manager.stop.is_set() or self.store.get(run_id)["status"] == "cancelled":
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    time.sleep(.1)
            finally:
                self.assert_stopped(run_id)
        if self.store.get(run_id)["status"] == "cancelled":
            return
        if timed_out:
            self.manager.execution_fds(run_id)
            self.store.update(run_id, status="failed", finished_at=now(), error="budget_exhausted: native worker hard deadline",
                              result={"execution_status": "budget_exhausted", "hard_deadline": True, **DISCLOSURE})
            return
        if process is None or process.returncode not in {0, 1}:
            raise RuntimeError("RoboCasa worker exited without a valid result publication")
        outer = _read(folder / "result.json")
        result = artifacts.read_json(outer["result_reference"])
        if result != {key: val for key, val in outer.items() if key != "result_reference"}:
            raise RuntimeError("Worker result pointer differs from its immutable evidence")
        expected = {"schema": "robocasa-stream-result.v1", "execution_id": value["id"], "stream_id": stream["stream_id"],
                    "owner_id": run_id, "seed": stream["eval_seed"], "plan_sha256": value["plan_sha256"],
                    "model_sha256": value["model_binding"]["identity_sha256"], "runtime_sha256": value["runtime_sha256"], **DISCLOSURE}
        if any(result.get(key) != val for key, val in expected.items()):
            raise RuntimeError("Worker result differs from its frozen execution identity")
        state = self.ledger.context(stream["stream_id"])
        status = result.get("status")
        if (status not in {"completed", "case_budget_reached", "budget_exhausted", "cancelled", "error"}
                or type(result.get("cursor")) is not int or type(result.get("new_cases")) is not int
                or not 0 <= result["new_cases"] <= budget["case_budget"]
                or result.get("cursor") != state["cursor"] or result.get("new_cases") != state["cursor"] - before
                or type(result.get("replayed_cases")) is not int or not 0 <= result["replayed_cases"] <= before
                or type(result.get("replayed_actions")) is not int or not 0 <= result["replayed_actions"] <= budget["action_budget"]
                or process.returncode != (0 if status == "completed" else 1)):
            raise RuntimeError("Worker result differs from its durable case progress or exit status")
        if result["official_score_available"] is not False:
            raise RuntimeError("Worker cannot claim an official score")
        if (status in {"completed", "case_budget_reached"} or result["new_cases"]) and result["replayed_cases"] != before:
            raise RuntimeError("Worker omitted reconstruction of the completed prefix")
        if status == "completed" and state["cursor"] != stream["requested_cases"]:
            raise RuntimeError("Worker completion omitted frozen cases")
        if status == "case_budget_reached" and (result["new_cases"] != budget["case_budget"] or state["cursor"] == stream["requested_cases"]):
            raise RuntimeError("Worker case budget result differs from its requested batch")
        last = result.get("last_attempt")
        if last is not None:
            with self.ledger._connection() as db:
                actual = self.ledger._attempt(db, stream["stream_id"], last["attempt_id"])
            if actual != last or last["owner_id"] != run_id:
                raise RuntimeError("Worker attempt differs from its durable ledger")
        self.manager.execution_fds(run_id)  # Fence publication after all process groups exited.
        outer_status = "succeeded" if status in {"completed", "case_budget_reached"} else "cancelled" if status == "cancelled" else "failed"
        self.store.update(run_id, status=outer_status, finished_at=now(),
                          result={**outer, "execution_status": status}, error=None if outer_status == "succeeded" else status + ": " + str(result.get("error")))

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
