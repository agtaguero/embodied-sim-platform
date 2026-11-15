"""Read-only legacy RoboTwin definitions and evidence; execution uses robotwin_serial."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import threading

from fastapi import HTTPException

from ..evaluation_protocols import digest
from local_platform.benchmarks.context import frozen_context
from .ledger import RoboTwinAdmissionLedger, LedgerError

PROFILE = "robotwin-easy-hard.v2"
TERMINAL = {"succeeded", "failed", "cancelled"}


def read_file(path, *, maximum=64 * 1024**2, expected=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Frozen artifact path or size is invalid")
    raw = path.read_bytes()
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Frozen artifact bytes changed")
    return json.loads(raw)


class RoboTwinExecutionService:

    def __init__(self, manager, plans, registry):
        self.manager, self.store, self.plans, self.registry = manager, manager.store, plans, registry
        self.directory = (manager.directory / "robotwin-executions").resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = (manager.directory / "platform.sqlite3").resolve()
        self.ledger = RoboTwinAdmissionLedger(self.database)
        self.lock = threading.RLock()
        with self.store.lock, self.store.db:
            self.store.db.executescript("""
                CREATE TABLE IF NOT EXISTS robotwin_executions (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL, sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robotwin_execution_keys (
                    key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, execution_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robotwin_stream_runs (
                    run_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, stream_id TEXT NOT NULL,
                    created_at TEXT NOT NULL, request TEXT NOT NULL, status TEXT NOT NULL,
                    error TEXT, run_deleted INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS robotwin_stream_history ON robotwin_stream_runs(stream_id,created_at);
                CREATE TRIGGER IF NOT EXISTS robotwin_run_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='robotwin_native'
                BEGIN UPDATE robotwin_stream_runs SET status=NEW.status,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id; END;
                CREATE TRIGGER IF NOT EXISTS robotwin_run_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='robotwin_native'
                BEGIN UPDATE robotwin_stream_runs SET run_deleted=1 WHERE run_id=OLD.id; END;
            """)

    @staticmethod
    def _page(offset, limit):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "分页范围无效")

    def options(self, *, offset=0, limit=50):
        page = self.plans.list(offset=offset, limit=limit)
        items = []
        for item in page["items"]:
            plan = item["plan"]
            protocol = plan["protocol"]["id"]
            items.append({"id": item["id"], "name": item["name"], "protocol_id": protocol,
                          "plan_sha256": plan["sha256"], "archived": item["archived"],
                          "executable": False})
        models = self.registry.catalog()
        if "items" not in models:
            # The fixed-family registry also supports direct status reads.
            reason = models.get("error")
            row = {**models, "reasons": [reason] if reason else [],
                   "can_validate": models.get("status") != "VALIDATING"}
            configured = False
            try:
                configuration = self.registry._config()
                configured = all(Path(configuration[key]).exists() for key in
                                 ("binding_path", "native_python", "model_python", "native_source"))
            except (AttributeError, OSError, ValueError, TypeError):
                configured = models.get("status") in {"READY", "VALIDATING"}
            row["can_validate"] = configured and models.get("status") != "VALIDATING"
            models = {"items": [row], "configured": configured, "reasons": [reason] if reason else []}
        return {"protocol_id": PROFILE, "plans": {**page, "items": items}, "models": models,
                "capacity": self.manager.compute_lock.snapshot()}

    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute("SELECT document,sha256 FROM robotwin_executions WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "双臂执行不存在")
        value = json.loads(row["document"])
        if digest(value) != row["sha256"] or value["id"] != identifier:
            raise HTTPException(409, "双臂冻结定义摘要已改变")
        if "benchmark_context" in value:
            try:
                plan = read_file(value["plan_reference"]["path"], expected=value["plan_reference"]["sha256"])
                frozen_context(value, plan)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise HTTPException(409, str(exc)) from exc
        return value

    def _stream(self, value, stream_id):
        stream = next((item for item in value["streams"] if item["stream_id"] == stream_id), None)
        if stream is None:
            raise HTTPException(404, "配置不属于该冻结执行")
        return stream

    def _latest(self, stream_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robotwin_stream_runs WHERE stream_id=? ORDER BY rowid DESC LIMIT 1", (stream_id,)).fetchone()
        return dict(row) if row else None

    def get(self, identifier):
        value = self._load(identifier)
        reasons = []
        streams = []
        with self.ledger._connection() as db:
            db.execute("BEGIN")
            for frozen in value["streams"]:
                item = {key: deepcopy(val) for key, val in frozen.items() if key != "runtime_reference"}
                if db.execute("SELECT 1 FROM robotwin_admission_streams WHERE id=?", (item["stream_id"],)).fetchone() is None:
                    state = {"status": "unbound", "next_seed": 100000 * (1 + item["eval_seed"]), "next_slot": 0, "zero_action_streak": 0}
                else:
                    try:
                        state = self.ledger._state(db, item["stream_id"])
                    except (LedgerError, ValueError, KeyError, TypeError) as exc:
                        raise HTTPException(409, "双臂候选账本已改变：" + str(exc)) from exc
                counts = db.execute("SELECT COUNT(*),COALESCE(SUM(success),0) FROM robotwin_admission_slots WHERE stream_id=? AND slot_index<?",
                                    (item["stream_id"], item["requested_slots"])).fetchone()
                rejected = db.execute("SELECT COUNT(*) FROM robotwin_admission_attempts WHERE stream_id=? AND status='rejected'", (item["stream_id"],)).fetchone()[0]
                latest = db.execute("SELECT * FROM robotwin_stream_runs WHERE stream_id=? ORDER BY rowid DESC LIMIT 1", (item["stream_id"],)).fetchone()
                latest = dict(latest) if latest else None
                cumulative = json.loads(latest["request"]) if latest else None
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='robotwin_configuration_budgets'").fetchone():
                    charged = db.execute("SELECT binding,attempts,seconds FROM robotwin_configuration_budgets WHERE stream_id=?", (item["stream_id"],)).fetchone()
                    if charged:
                        ceilings = json.loads(charged["binding"])
                        if cumulative is None:
                            cumulative = {"candidate_budget": ceilings["max_candidates"], "wall_seconds": ceilings["max_wall_seconds"],
                                          "candidate_wall_seconds": ceilings["candidate_wall_seconds"]}
                        cumulative.update(used_candidates=charged["attempts"], charged_wall_seconds=charged["seconds"])
                active = latest is not None and (latest["status"] not in TERMINAL or any(
                    latest["run_id"] in owners for owners in (self.manager.executing, self.manager.processes,
                    self.manager.policy_processes, getattr(self.manager, "execution_leases", {}),
                    getattr(self.manager, "_pending_execution_cleanup", {}))))
                remaining = item["requested_slots"] - counts[0]
                stopped = state["status"] in {"halted", "cancelled", "running"} or latest is not None
                permanent = state.get("halt_reason") in {"zero_action_limit", "seed_exhausted"}
                status = (latest["status"].upper() if active else "COMPLETE" if remaining == 0 and not state.get("halt_reason")
                          else "BLOCKED" if reasons or permanent else "STOPPED" if stopped else "READY")
                item.update(full_denominator=100, scored=counts[0], success=counts[1], failure=counts[0]-counts[1],
                            rejected=rejected, unexecuted=remaining, status=status, state=state, reasons=list(reasons),
                            next_seed=state["next_seed"], zero_action_streak=state["zero_action_streak"],
                            model_sha256=value["model_binding"]["identity_sha256"], run_id=latest["run_id"] if latest else None,
                            can_execute=False,
                            can_resume=False,
                            can_cancel=active and latest["status"] not in TERMINAL, budget=cumulative)
                if state.get("halt_reason"):
                    item["reasons"].append(state["halt_reason"])
                if latest and latest.get("error"):
                    item["reasons"].append(latest["error"])
                streams.append(item)
        public = {key: value[key] for key in ("id", "name", "plan_id", "model_id", "model_name", "created_at", "classification", "requested_cases", "official_denominator")}
        public["benchmark_context"] = deepcopy(value.get("benchmark_context"))
        public.update(streams=streams, reasons=reasons, protocol_id=PROFILE, official_score_available=False,
                      reference_pipeline_conformance="NOT_VERIFIED", retired=True)
        for name in ("scored", "success", "failure", "rejected", "unexecuted"):
            public[name] = sum(item[name] for item in streams)
        public["status"] = ("COMPLETE" if all(item["status"] == "COMPLETE" for item in streams) else
                            "RUNNING" if any(item["can_cancel"] for item in streams) else
                            "BLOCKED" if reasons or any(item["status"] == "BLOCKED" for item in streams) else "INCOMPLETE")
        return public

    def list(self, *, offset=0, limit=50):
        self._page(offset, limit)
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM robotwin_executions").fetchone()[0]
            ids = [row[0] for row in self.store.db.execute("SELECT id FROM robotwin_executions ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (limit, offset))]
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

    def assert_stopped(self, run_id):
        """Keep process ownership registered until both outer and model groups exit."""
        from local_platform.native.processes import reap_owned_processes
        with self.manager.proc_lock:
            process = self.manager.processes.get(run_id)
        if process is not None:
            self.manager.terminate(process)
        reap_owned_processes(self.manager.directory / "runs" / run_id / "processes.json")
        with self.manager.proc_lock:
            if self.manager.processes.get(run_id) is process:
                self.manager.processes.pop(run_id, None)

    def candidates(self, identifier, stream_id, *, offset=0, limit=25):
        self._page(offset, limit)
        self._stream(self._load(identifier), stream_id)
        with self.ledger._connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM robotwin_admission_attempts WHERE stream_id=?", (stream_id,)).fetchone()[0]
            rows = db.execute("SELECT * FROM robotwin_admission_attempts WHERE stream_id=? ORDER BY candidate_seed,attempt LIMIT ? OFFSET ?", (stream_id, limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    @staticmethod
    def _candidate_bytes(item, folder, *, maximum=8 * 1024**2):
        path = Path(item["path"])
        if (folder.resolve() != folder or path.parent != folder or path.resolve() != path
                or path.is_symlink() or not path.is_file() or type(item["size_bytes"]) is not int
                or not 0 <= item["size_bytes"] <= maximum):
            raise ValueError("Candidate evidence path or byte budget is invalid")
        with path.open("rb") as stream:
            raw = stream.read(maximum + 1)
        if len(raw) != item["size_bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("Candidate evidence digest changed")
        return raw

    def candidate(self, identifier, stream_id, seed, attempt):
        self._stream(self._load(identifier), stream_id)
        if type(seed) is not int or not 0 <= seed <= 2**32 - 1 or type(attempt) is not int or attempt < 1:
            raise HTTPException(422, "候选种子或尝试编号无效")
        try:
            with self.ledger._connection() as db:
                db.execute("BEGIN")
                row = db.execute("SELECT * FROM robotwin_admission_attempts WHERE stream_id=? AND candidate_seed=? AND attempt=?", (stream_id, seed, attempt)).fetchone()
                if not row:
                    raise HTTPException(404, "候选尝试不存在")
                row = dict(row)
                token = {key: row[key] for key in ("stream_id", "candidate_seed", "attempt", "slot_index", "run_id")}
                begin = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND kind='candidate_started' "
                    "AND json_extract(document,'$.token.candidate_seed')=? AND json_extract(document,'$.token.attempt')=?",
                    (stream_id, seed, attempt)).fetchone()
                if self.ledger._event_document(begin).get("token") != token:
                    raise ValueError("Candidate start token differs from the selected seed/attempt")
                last = row["final_sequence"] or self.ledger._state(db, stream_id)["sequence"]
                event_rows = db.execute("SELECT * FROM robotwin_admission_events WHERE stream_id=? AND sequence>=? AND sequence<=? ORDER BY sequence LIMIT 33",
                    (stream_id, begin["sequence"], last)).fetchall()
                if len(event_rows) > 32:
                    raise ValueError("Candidate event coverage exceeds its bounded lifecycle")
                events = [self.ledger._event_document(item) for item in event_rows]
            if not re.fullmatch(r"rwc-[0-9a-f]{32}", row["run_id"]):
                raise ValueError("Candidate artifact directory is not registered")
            folder = self.directory / "streams" / stream_id / row["run_id"]
            result = None
            if row["final_sequence"] is not None and event_rows[-1]["kind"] == "candidate_finished":
                finished = events[-1]
                if finished.get("token") != token:
                    raise ValueError("Candidate final token differs from the selected seed/attempt")
                references = finished["references"]
                matches = [item for item in references if item["path"] == str(folder / "result.json")]
                if len(matches) != 1:
                    raise ValueError("Candidate has no unique ledger-bound result reference")
                result = json.loads(self._candidate_bytes(matches[0], folder))
                if (result.get("token") != token or result.get("outcome") != row["outcome"]
                        or result.get("returned_actions") != row["returned_actions"]
                        or result.get("success") is not bool(row["success"])
                        or result.get("references") != [item for item in references if item is not matches[0]]):
                    raise ValueError("Candidate result differs from its durable admission outcome")
                for item in result["references"]:
                    self._candidate_bytes(item, folder)
                for name, item in result["images"].items():
                    if not re.fullmatch(r"(?:before|after)_(?:cam_high|cam_left_wrist|cam_right_wrist)", name):
                        raise ValueError("Candidate image key is outside the registered camera profile")
                    if Path(item["path"]).suffix != ".png":
                        raise ValueError("Candidate image requires PNG")
                    self._candidate_bytes(item, folder)
            media = [{"name": name, "sha256": item["sha256"], "url": f"/api/robotwin-executions/{identifier}/streams/{stream_id}/candidates/{seed}/{attempt}/images/{name}"}
                     for name, item in (result or {}).get("images", {}).items()]
            return {"attempt": row, "events": events, "result": result, "media": media}
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise HTTPException(409, "候选证据校验失败：" + str(exc)) from exc

    def image(self, identifier, stream_id, seed, attempt, name):
        detail = self.candidate(identifier, stream_id, seed, attempt)
        item = (detail["result"] or {}).get("images", {}).get(name)
        if not item:
            raise HTTPException(404, "候选相机文件不存在")
        # candidate() verified the ledger-bound result, every reference and media path.
        return Path(item["path"])
