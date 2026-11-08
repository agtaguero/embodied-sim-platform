"""Durable native configuration attempts on the platform's existing run queue."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import socket
import threading
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest
from ..model_control import atomic_json, now
from ..native_processes import process_identity, reap_owned_processes
from .contract import MODEL_ID, PROFILE, execution_contract
from .contracts import PROTOCOL_ID, read_json, sealed, verify_seal
from .models import ExecutionCreate, RunBudget
from .native import invocation, policy_invocation
from .preflight import freeze
from .process import execute

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "robodojo_native"
TERMINAL = {"succeeded", "failed", "cancelled"}
DISCLOSURE = {"official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class RoboDojoExecutionService:
    def __init__(self, manager, plans, *, project=ROOT):
        self.manager, self.store, self.plans = manager, manager.store, plans
        self.project = Path(project).resolve()
        self.lock = threading.RLock()
        with self.store.lock, self.store.db:
            self.store.db.executescript("""
                CREATE TABLE IF NOT EXISTS robodojo_executions (
                    id TEXT PRIMARY KEY,created_at TEXT NOT NULL,document TEXT NOT NULL,sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robodojo_execution_keys (
                    key TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,execution_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS robodojo_stream_runs (
                    run_id TEXT PRIMARY KEY,execution_id TEXT NOT NULL,stream_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,status TEXT NOT NULL,error TEXT,run_deleted INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS robodojo_attempt_history ON robodojo_stream_runs(stream_id,created_at);
                CREATE TABLE IF NOT EXISTS robodojo_attempt_state (
                    run_id TEXT PRIMARY KEY,phase TEXT NOT NULL,result TEXT,sha256 TEXT);
                CREATE TRIGGER IF NOT EXISTS robodojo_run_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='robodojo_native'
                BEGIN UPDATE robodojo_stream_runs SET status=NEW.status,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id; END;
                CREATE TRIGGER IF NOT EXISTS robodojo_run_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='robodojo_native'
                BEGIN UPDATE robodojo_stream_runs SET run_deleted=1 WHERE run_id=OLD.id; END;
            """)

    def options(self, *, offset=0, limit=50):
        page = self.plans.list(offset=offset, limit=limit)
        return {"protocol_ids": [PROTOCOL_ID], "execution_profile": PROFILE,
                "plans": {**page, "items": [{"id": row["id"], "name": row["name"],
                    "protocol_id": row["plan"]["protocol"]["id"], "archived": row["archived"]} for row in page["items"]]},
                "models": {"items": [{"id": MODEL_ID, "name": "RoboDojo Pi05 / arx_x5 / seed 0",
                    "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}]},
                "retry_rule": "restart_configuration_from_first_case_with_fresh_policy",
                "capacity": self.manager.compute_lock.snapshot(), **DISCLOSURE}

    def _build(self, payload):
        request = ExecutionCreate.model_validate(payload).model_dump()
        record = self.plans.get(request["plan_id"], full=True)
        if record["archived"] or any(record["binding"][key] != "current" for key in ("catalog_status", "planner_status")):
            raise HTTPException(409, "需要未归档且身份有效的新计划")
        try:
            contract = execution_contract(record["plan"])
            preflight = freeze(self.project, configurations=[row["configuration_id"] for row in contract["streams"]],
                               asset_component=request["asset_component"])
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "RoboDojo 原生预检未通过：" + str(exc)) from exc
        return {"request": request, "plan": record["plan"], "plan_name": record["name"],
                "contract": contract, "preflight": preflight}

    def preview(self, payload):
        built = self._build(payload)
        return {"plan_id": payload["plan_id"], "classification": built["plan"]["classification"],
                "streams": built["contract"]["streams"], "requested_cases": built["plan"]["requested_cases"],
                "ready": True, "readiness_scope": "inputs_verified_native_validation_pending",
                "retry_rule": built["contract"]["retry_rule"], **DISCLOSURE}

    def create(self, payload, key=None, *, _prepared=None):
        request = ExecutionCreate.model_validate(payload).model_dump()
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 240):
            raise HTTPException(422, "幂等键长度应为1–240")
        # No engine/asset scan under either the service or lifecycle mutex.
        with self.lock:
            existing = self._idempotent(key, request)
            if existing:
                return self.get(existing)
        built = _prepared if _prepared is not None else self._build(request)
        with self.lock:
            existing = self._idempotent(key, request)
            if existing:
                return self.get(existing)
            if built["request"] != request:
                raise HTTPException(409, "预检请求与创建请求不同")
            identifier = "rdj-" + uuid.uuid4().hex
            value = {"id": identifier, "created_at": now(), "name": request["name"] or built["plan_name"],
                     "plan_id": request["plan_id"], "model_id": MODEL_ID, "protocol_id": PROTOCOL_ID,
                     "plan": built["plan"], "contract": built["contract"], "preflight": built["preflight"],
                     "classification": built["plan"]["classification"],
                     "requested_cases": built["plan"]["requested_cases"],
                     "streams": [{**row, "stream_id": "rdj-" + digest([identifier, row["configuration_id"], row["eval_seed"]])}
                                 for row in built["contract"]["streams"]]}
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO robodojo_executions VALUES(?,?,?,?)",
                                      (identifier, value["created_at"], encode(value), digest(value)))
                if key:
                    self.store.db.execute("INSERT INTO robodojo_execution_keys VALUES(?,?,?)", (key, digest(request), identifier))
            return self.get(identifier)

    def _idempotent(self, key, request):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robodojo_execution_keys WHERE key=?", (key,)).fetchone() if key else None
        if row and row["request_sha256"] != digest(request):
            raise HTTPException(409, "幂等键已用于不同请求")
        return row["execution_id"] if row else None

    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute("SELECT document,sha256 FROM robodojo_executions WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "RoboDojo 执行不存在")
        value = json.loads(row["document"])
        if digest(value) != row["sha256"] or value["id"] != identifier:
            raise HTTPException(409, "冻结执行定义已改变")
        return value

    @staticmethod
    def _stream(value, stream_id):
        stream = next((row for row in value["streams"] if row["stream_id"] == stream_id), None)
        if stream is None:
            raise HTTPException(404, "原生配置流不存在")
        return stream

    def _latest(self, stream_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robodojo_stream_runs WHERE stream_id=? ORDER BY created_at DESC,run_id DESC LIMIT 1",
                                        (stream_id,)).fetchone()
        return dict(row) if row else None

    def _active(self, row):
        return row is not None and (row["status"] not in TERMINAL or any(row["run_id"] in getattr(self.manager, name, {})
            for name in ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup")))

    def get(self, identifier):
        value = self._load(identifier)
        streams = []
        for stream in value["streams"]:
            latest = self._latest(stream["stream_id"])
            active = self._active(latest)
            complete = bool(latest and latest["status"] == "succeeded" and not latest["run_deleted"] and not active)
            status = "cleaning_up" if active and latest["status"] in TERMINAL else latest["status"] if latest else "ready"
            with self.store.lock:
                state = self.store.db.execute("SELECT phase,result FROM robodojo_attempt_state WHERE run_id=?",
                                              (latest["run_id"],)).fetchone() if latest else None
            result = json.loads(state["result"]) if state and state["result"] else {}
            streams.append({**stream, "status": status,
                            "run_id": latest["run_id"] if latest else None, "results_complete": complete,
                            "state": {}, "phase": state["phase"] if state else "not_started",
                            "evaluated_cases": result.get("evaluated_cases", 0), "successes": result.get("successes", 0),
                            "task_failures": result.get("task_failures", 0),
                            "can_execute": latest is None, "can_resume": latest is not None and not active and not complete,
                            "can_cancel": active and latest["status"] not in TERMINAL,
                            "error": latest["error"] if latest else None})
        return {**{key: value[key] for key in ("id", "created_at", "name", "plan_id", "model_id", "protocol_id",
                                             "classification", "requested_cases")}, "streams": streams,
                "results_complete": all(row["results_complete"] for row in streams),
                "protocol_expected_cases": value["plan"]["protocol_expected_cases"], "deviations": value["plan"]["deviations"],
                "retry_rule": value["contract"]["retry_rule"], **DISCLOSURE}

    def list(self, *, offset=0, limit=50):
        self.plans._page(offset, limit, 100)
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM robodojo_executions").fetchone()[0]
            rows = self.store.db.execute("SELECT id FROM robodojo_executions ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                                        (limit, offset)).fetchall()
        return {"items": [self.get(row[0]) for row in rows], "total": total, "offset": offset, "limit": limit}

    def _verify(self, value):
        record = self.plans.get(value["plan_id"], full=True)
        if (record["archived"] or record["plan"] != value["plan"]
                or any(record["binding"][key] != "current" for key in ("catalog_status", "planner_status"))):
            raise HTTPException(409, "来源方案已归档或身份已变化")
        if execution_contract(record["plan"]) != value["contract"]:
            raise HTTPException(409, "原生执行契约已改变")
        current = freeze(self.project, configurations=[row["configuration_id"] for row in value["streams"]],
                         asset_component=value["preflight"]["asset_component"])
        if current != value["preflight"]:
            raise HTTPException(409, "原生源码、模型、资产或运行环境已改变，请创建新执行")
        return current

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None):
        budget = RunBudget.model_validate(budget).model_dump()
        value = self._load(identifier)
        stream = self._stream(value, stream_id)
        if _preflight is None:
            self._verify(value)
        else:
            _preflight.check(value)
        with self.lock, self.manager.proc_lock:
            latest = self._latest(stream_id)
            if self._active(latest):
                raise HTTPException(409, "前一尝试尚在运行或清理")
            if latest:
                if not resume:
                    raise HTTPException(409, "已有尝试，需显式重试该配置")
                self.assert_stopped(latest["run_id"])
                if latest["status"] == "succeeded" and not latest["run_deleted"]:
                    return self.get(identifier)
            run_id = uuid.uuid4().hex[:16]
            run = {"id": run_id, "status": "queued", "created_at": now(), "source_kind": SOURCE,
                   "robodojo_execution_id": identifier, "robodojo_stream_id": stream_id,
                   "benchmark_id": "robodojo", "backend_id": "isaacsim", "task_id": stream["configuration_id"],
                   "model_id": MODEL_ID, "purpose": "model_evaluation", "policy_id": "registered",
                   "episodes": stream["requested_cases"], "seed": stream["eval_seed"], "max_steps": stream["max_steps"],
                   "max_wall_seconds": budget["wall_seconds"], "capture_mode": "video", "_robodojo_budget": budget,
                   "execution_binding": {"robodojo_definition_sha256": digest(value)}}
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run_id, "queued", run["created_at"], encode(run)))
                self.store.db.execute("INSERT INTO robodojo_stream_runs(run_id,execution_id,stream_id,created_at,status) VALUES(?,?,?,?,?)",
                                      (run_id, identifier, stream_id, run["created_at"], "queued"))
                self.store.db.execute("INSERT INTO robodojo_attempt_state(run_id,phase) VALUES(?,?)", (run_id, "queued"))
            self.store.log(run_id, "RoboDojo 原生配置入队；重试从首例重新运行，不续接旧策略随机流。")
            self.manager.queue.put(run_id)
            return self.get(identifier)

    def cancel(self, identifier, stream_id):
        self._stream(self._load(identifier), stream_id)
        latest = self._latest(stream_id)
        if latest and latest["status"] not in TERMINAL:
            self.manager.cancel(latest["run_id"])
        return self.get(identifier)

    def _run(self, run_id):
        run = self.store.get(run_id, private=True)
        value = self._load(run["robodojo_execution_id"])
        stream = self._stream(value, run["robodojo_stream_id"])
        if run["execution_binding"]["robodojo_definition_sha256"] != digest(value):
            raise HTTPException(409, "队列运行与冻结定义不符")
        return run, value, stream

    def prepare_run(self, run_id):
        _, value, _ = self._run(run_id)
        self._verify(value)

    def assert_stopped(self, run_id):
        run, value, stream = self._run(run_id)
        path = self.manager.directory / "runs" / run_id / "native/processes.json"
        if not path.exists():
            return
        registry = read_json(path, limit=64 * 1024)
        expected = {"run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"]}
        if registry.get("context") != expected:
            raise RuntimeError("Native process ownership differs from the queued run")
        owner = registry["worker_identity"]
        if owner["pid"] != os.getpid():
            try:
                current = process_identity(owner["pid"])
            except FileNotFoundError:
                current = None
            if current == owner:
                raise RuntimeError("Previous native supervisor is still alive")
        reap_owned_processes(path)

    def execute_environment(self, run_id):
        run, value, stream = self._run(run_id)
        if run["status"] != "queued":
            return
        # Native server binds its own socket; a competing bind fails closed and
        # readiness also checks PID ownership, never connecting to a stranger.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        output = self.manager.directory / "runs" / run_id / "native"
        spec = invocation(self.project, output, task=stream["configuration_id"], seed=stream["eval_seed"],
                          run_id=run_id, policy_port=port,
                          episodes=stream["requested_cases"] if stream["budget_kind"] == "custom" else None)
        policy = policy_invocation(self.project, value["preflight"]["checkpoint_path"],
                                   task=stream["configuration_id"], policy_port=port)
        with self.manager.proc_lock:
            if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                return
            self.store.update(run_id, status="running", started_at=now(), phase="loading_policy")
        cancelled = lambda: self.manager.stop.is_set() or self.store.get(run_id)["status"] == "cancelled"
        result = execute(spec, policy, value["preflight"]["layouts"][stream["configuration_id"]], policy_port=port,
                         **run["_robodojo_budget"], cancelled=cancelled,
                         phase=lambda phase: self._phase(run_id, phase),
                         lease_fds=self.manager.execution_fds(run_id),
                         ownership={"run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"]})
        for case, case_id in zip(result["cases"], stream["case_ids"]):
            case["case_id"] = case_id
        result = sealed({**result, "execution_id": value["id"], "stream_id": stream["stream_id"],
                         "plan_sha256": value["plan"]["sha256"], "preflight_sha256": value["preflight"]["sha256"]})
        atomic_json(output / "platform-result.json", result)
        self.manager.execution_fds(run_id)
        with self.store.lock, self.store.db:
            self.store.db.execute("UPDATE robodojo_attempt_state SET result=?,sha256=?,phase='finished' WHERE run_id=?",
                                  (encode(result), result["sha256"], run_id))
        with self.manager.proc_lock:
            if self.store.get(run_id)["status"] == "cancelled":
                return
            status = "succeeded" if result["status"] == "completed" else "failed"
            self.store.update(run_id, status=status, finished_at=now(), result=result,
                              error=None if status == "succeeded" else result["stop_reason"] or result["status"])

    def _phase(self, run_id, phase):
        # Cancelled runs are terminal in Store; cleanup evidence still advances
        # in the attempt ledger without rewriting that cancellation barrier.
        with self.store.lock, self.store.db:
            self.store.db.execute("UPDATE robodojo_attempt_state SET phase=? WHERE run_id=?", (phase, run_id))
        self.store.update(run_id, phase=phase)

    def attempts(self, identifier, stream_id, *, offset=0, limit=25):
        self._stream(self._load(identifier), stream_id)
        self.plans._page(offset, limit, 100)
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM robodojo_stream_runs WHERE stream_id=?", (stream_id,)).fetchone()[0]
            rows = self.store.db.execute("SELECT * FROM robodojo_stream_runs WHERE stream_id=? ORDER BY created_at DESC,run_id DESC LIMIT ? OFFSET ?",
                                        (stream_id, limit, offset)).fetchall()
        return {"items": [dict(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    def attempt(self, identifier, stream_id, run_id):
        value = self._load(identifier)
        self._stream(value, stream_id)
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM robodojo_stream_runs WHERE execution_id=? AND stream_id=? AND run_id=?",
                                        (identifier, stream_id, run_id)).fetchone()
        if row is None:
            raise HTTPException(404, "原生尝试不存在")
        if row["run_deleted"]:
            return {**dict(row), "evidence_state": "deleted", "result": None}
        with self.store.lock:
            state = self.store.db.execute("SELECT * FROM robodojo_attempt_state WHERE run_id=?", (run_id,)).fetchone()
        result = json.loads(state["result"]) if state["result"] is not None else None
        if result is not None:
            verify_seal(result)
            if (result["sha256"] != state["sha256"] or result["preflight_sha256"] != value["preflight"]["sha256"]
                    or result["run_id"] != run_id or result["execution_id"] != identifier or result["stream_id"] != stream_id):
                raise HTTPException(409, "结果与冻结执行身份不符")
        return {**dict(row), "phase": state["phase"], "result": result, **DISCLOSURE}

    def video(self, identifier, stream_id, run_id, case_id, camera):
        detail = self.attempt(identifier, stream_id, run_id)
        result = detail["result"]
        case = next((row for row in result["cases"] if row["case_id"] == case_id), None) if result else None
        video = case["videos"].get(camera) if case else None
        if video is None:
            raise HTTPException(404, "此案例没有已登记的相机录像")
        path = Path(video["path"])
        root = self.manager.directory / "runs" / run_id / "native"
        if (path.resolve() != path or not path.is_relative_to(root) or not path.is_file()
                or path.stat().st_size != video["size_bytes"]):
            raise HTTPException(409, "录像路径或大小与案例证据不符")
        sha = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024**2), b""):
                sha.update(block)
        if sha.hexdigest() != video["sha256"]:
            raise HTTPException(409, "录像内容已变化")
        return path
