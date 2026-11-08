"""Frozen bilateral configurations on the platform's existing owned run queue."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest, get_protocol, verify_plan
from ..benchmark_context import benchmark_context, frozen_context
from ..model_control import atomic_json, now
from .ledger import RoboTwinAdmissionLedger, LedgerError
from .models import ExecutionCreate, RunBudget

ROOT = Path(__file__).resolve().parents[2]
PROFILE = "robotwin-easy-hard.v2"
SOURCE = "robotwin_native"
TERMINAL = {"succeeded", "failed", "cancelled"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_file(path, *, maximum=64 * 1024**2, expected=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Frozen artifact path or size is invalid")
    raw = path.read_bytes()
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Frozen artifact bytes changed")
    return json.loads(raw)


def reference(path):
    raw = Path(path).read_bytes()
    return {"path": str(Path(path).resolve()), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


class RoboTwinExecutionService:
    def __init__(self, manager, plans, registry):
        self.manager, self.store, self.plans, self.registry = manager, manager.store, plans, registry
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, OSError, RuntimeError):
            ffmpeg = os.environ.get("SIM_PLATFORM_FFMPEG", "")  # Worker records capture failure independently.
        self.ffmpeg = ffmpeg if Path(ffmpeg).is_absolute() else ""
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
                          "executable": protocol == PROFILE and not item["archived"]})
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

    def _probe(self, binding, configurations):
        # Explicit preview/dispatch only; GET paths never launch a probe or GPU.
        path = self.directory / ("probe-" + uuid.uuid4().hex + ".json")
        atomic_json(path, {"source_path": binding["native_source"], "configurations": [
            {"task_id": item["task_id"], "difficulty": item["groups"]["difficulty"]} for item in configurations]})
        try:
            result = subprocess.run([binding["native_python"], "-m", "local_platform.robotwin_execution.probe",
                                     "--batch", str(path), "--timeout", "120"],
                                    cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
                                    capture_output=True, text=True, timeout=125, check=True)
            if len(result.stdout) > 32 * 1024**2:
                raise ValueError("Runtime probe exceeds its bounded result limit")
            items = json.loads(result.stdout)["items"]
            if len(items) != len(configurations):
                raise ValueError("Runtime probe configuration coverage differs")
            return items
        finally:
            path.unlink(missing_ok=True)

    def _build(self, payload):
        payload = ExecutionCreate.model_validate(payload).model_dump()
        record = self.plans.get(payload["plan_id"], full=True)
        plan = record["plan"]
        verify_plan(plan)
        reasons = []
        if record["archived"]:
            reasons.append("已归档计划不可执行")
        if plan["protocol"]["id"] != PROFILE:
            reasons.append("官方双臂入口需要独立的 RoboTwin v2 计划，历史v1不会自动转换")
        if record["binding"]["catalog_status"] != "current" or record["binding"]["planner_status"] != "current":
            reasons.append("冻结计划的目录或计划实现已变化")
        model = self.registry.model(payload["model_id"])
        fixed = None
        try:
            fixed = self.registry.binding(payload["model_id"])
        except (HTTPException, ValueError, OSError) as exc:
            reasons.append(str(getattr(exc, "detail", exc)))
        configs = plan["configurations"]
        if plan["protocol"]["id"] == PROFILE:
            original = {item["id"]: item for item in get_protocol(PROFILE)["configurations"]}
            for config in configs:
                if config["max_steps"] != original[config["id"]]["max_steps"]:
                    reasons.append(f"{config['id']} 必须保留原生动作调用上限")
        identities = []
        if not reasons:
            try:
                identities = self._probe(fixed, configs)
            except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
                reasons.append("原生执行条件未满足：" + str(exc)[:1500])
        streams = []
        for index, config in enumerate(configs):
            identity = identities[index] if identities else None
            if identity and (identity.get("task_id") != config["task_id"] or
                             identity.get("difficulty") != config["groups"]["difficulty"] or
                             identity.get("protocol_sha256") != plan["protocol"]["sha256"] or
                             identity.get("step_lim") != config["max_steps"]):
                reasons.append("原生身份与冻结配置不匹配：" + config["id"])
            for seed in config["eval_seeds"]:
                cases = [case for case in plan["cases"] if case["configuration_id"] == config["id"] and case["eval_seed"] == seed]
                if [case["scenario"].get("slot_index") for case in cases] != list(range(config["episodes"])):
                    reasons.append("案例必须保留有序有效位置前缀：" + config["id"])
                if any(item["code"] == "missing_dependency" for case in cases for item in case["blockers"]):
                    reasons.append("冻结案例仍有明确缺失依赖：" + config["id"])
                streams.append({"configuration_id": config["id"], "eval_seed": seed, "task_id": config["task_id"],
                                "difficulty": config["groups"].get("difficulty"), "requested_slots": len(cases),
                                "configuration_sha256": config["sha256"], "max_steps": config["max_steps"],
                                "runtime_identity": identity, "runtime_sha256": digest(identity) if identity else None})
        reasons = list(dict.fromkeys(reasons))
        value = {"request": payload, "plan_id": record["id"], "plan_name": record["name"],
                 "model_id": model["id"], "model_name": model["name"], "protocol_id": plan["protocol"]["id"],
                 "classification": plan["classification"], "requested_cases": plan["requested_cases"],
                 "official_denominator": 100 * len(streams), "ready": not reasons, "reasons": reasons,
                 "streams": streams, "plan": plan, "model_binding": fixed,
                 "benchmark_context": benchmark_context(plan, fixed) if fixed is not None and plan["protocol"]["id"] == PROFILE else None}
        return value

    @staticmethod
    def _preview(value):
        public = {key: deepcopy(item) for key, item in value.items() if key not in {"plan", "model_binding", "request", "streams"}}
        public["streams"] = [{key: item for key, item in stream.items() if key != "runtime_identity"} for stream in value["streams"]]
        for stream in public["streams"]:
            stream.update(full_denominator=100, scored=0, success=0, failure=0, rejected=0,
                          unexecuted=stream["requested_slots"], reasons=value["reasons"], status="READY" if value["ready"] else "BLOCKED")
        return public

    def preview(self, payload):
        return self._preview(self._build(payload))

    def create(self, payload, key=None, *, _prepared=None):
        payload = ExecutionCreate.model_validate(payload).model_dump()
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 240):
            raise HTTPException(422, "幂等键长度无效")
        request_sha = digest(payload)
        with self.lock:
            if key:
                with self.store.lock:
                    old = self.store.db.execute("SELECT * FROM robotwin_execution_keys WHERE key=?", (key,)).fetchone()
                if old:
                    if old["request_sha256"] != request_sha:
                        raise HTTPException(409, "幂等键已用于不同请求")
                    return self.get(old["execution_id"])
            built = self._build(payload) if _prepared is None else _prepared
            if not built["ready"]:
                raise HTTPException(409, built["reasons"])
            identifier = "rwe-" + uuid.uuid4().hex
            folder = self.directory / identifier
            folder.mkdir()
            atomic_json(folder / "plan.json", built["plan"])
            atomic_json(folder / "model-binding.json", built["model_binding"]["binding"])
            plan_ref, model_ref = reference(folder / "plan.json"), reference(folder / "model-binding.json")
            value = {key: deepcopy(item) for key, item in built.items() if key not in {"plan", "ready", "reasons"}}
            value.update(id=identifier, name=payload["name"] or built["plan_name"], created_at=now(),
                         plan_reference=plan_ref, model_reference=model_ref, plan_sha256=built["plan"]["sha256"],
                         protocol_sha256=built["plan"]["protocol"]["sha256"], capture=payload["capture"])
            # The complete model binding has its own immutable file; retain only lightweight qualification links here.
            value["model_binding"].pop("binding")
            for stream in value["streams"]:
                stream["stream_id"] = "rwa-" + digest([identifier, stream["configuration_id"], stream["eval_seed"]])
                path = folder / (stream["stream_id"] + ".json")
                atomic_json(path, stream.pop("runtime_identity"))
                stream["runtime_reference"] = reference(path)
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO robotwin_executions VALUES(?,?,?,?)", (identifier, value["created_at"], encode(value), digest(value)))
                if key:
                    self.store.db.execute("INSERT INTO robotwin_execution_keys VALUES(?,?,?)", (key, request_sha, identifier))
            # If interrupted here, dispatch idempotently completes the missing stream bindings from this saved definition.
            self._bind_streams(value)
            return self.get(identifier)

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

    def _bind_streams(self, value):
        for stream in value["streams"]:
            state = self.ledger.bind(execution_id=value["id"], configuration_id=stream["configuration_id"],
                eval_seed=stream["eval_seed"], protocol_sha256=value["protocol_sha256"],
                configuration_sha256=stream["configuration_sha256"], model_sha256=value["model_binding"]["identity_sha256"],
                runtime_sha256=stream["runtime_sha256"], max_steps=stream["max_steps"])
            if state["stream_id"] != stream["stream_id"]:
                raise HTTPException(409, "候选账本与冻结配置身份不符")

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
        try:
            self.registry.model(value["model_id"], require_ready=True)
        except (HTTPException, ValueError, OSError) as exc:
            reasons.append(str(getattr(exc, "detail", exc)))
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
                            can_execute=not active and remaining > 0 and not stopped and not reasons,
                            can_resume=not active and (remaining > 0 or state.get("halt_reason") == "cleanup_error") and stopped and not permanent and not reasons,
                            can_cancel=active and latest["status"] not in TERMINAL, budget=cumulative)
                if state.get("halt_reason"):
                    item["reasons"].append(state["halt_reason"])
                if latest and latest.get("error"):
                    item["reasons"].append(latest["error"])
                streams.append(item)
        public = {key: value[key] for key in ("id", "name", "plan_id", "model_id", "model_name", "created_at", "classification", "requested_cases", "official_denominator")}
        public["benchmark_context"] = deepcopy(value.get("benchmark_context"))
        public.update(streams=streams, reasons=reasons, protocol_id=PROFILE, official_score_available=False,
                      reference_pipeline_conformance="NOT_VERIFIED")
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

    def _verify(self, value):
        plan = read_file(value["plan_reference"]["path"], expected=value["plan_reference"]["sha256"])
        verify_plan(plan)
        frozen_context(value, plan)
        if plan["sha256"] != value["plan_sha256"]:
            raise HTTPException(409, "完整计划摘要已变化")
        source = self.plans.get(value["plan_id"], full=True)
        if source["archived"]:
            raise HTTPException(409, "来源计划已归档，不可启动或恢复")
        if (any(source.get("binding", {}).get(key) != "current" for key in ("catalog_status", "planner_status"))
                or source["plan"] != plan):
            raise HTTPException(409, "来源计划的固定协议、规划器或案例身份已变化；请重新检查方案")
        current = self.registry.binding(value["model_id"])
        if any(current.get(key) != value["model_binding"].get(key) for key in
               ("model_id", "identity_sha256", "qualification_sha256", "native_python", "model_python", "native_source")):
            raise HTTPException(409, "冻结模型资格已变化")
        read_file(value["model_reference"]["path"], expected=value["model_reference"]["sha256"])

    def _stopped(self, latest):
        if not latest:
            return
        run_id = latest["run_id"]
        with self.manager.proc_lock:
            if latest["status"] not in TERMINAL or run_id in self.manager.executing or run_id in self.manager.processes or run_id in self.manager.policy_processes or run_id in getattr(self.manager, "execution_leases", {}) or run_id in getattr(self.manager, "_pending_execution_cleanup", {}):
                raise HTTPException(409, "原worker仍在执行或清理，不能恢复")
        from .worker import reap_owned_processes
        path = self.manager.directory / "runs" / run_id / "processes.json"
        if path.exists():
            reap_owned_processes(path)

    def enqueue(self, identifier, stream_id, budget, *, resume=False, _preflight=None):
        budget = RunBudget.model_validate(budget).model_dump()
        with self.lock, self.manager.proc_lock:
            value = self._load(identifier)
            if _preflight is not None:
                _preflight.check(value)
            stream = self._stream(value, stream_id)
            latest = self._latest(stream_id)
            self._stopped(latest)
            if latest and not resume:
                raise HTTPException(409, "已有运行记录，需显式恢复，不能刷新累计预算")
            if _preflight is None:
                self._verify(value)
            self._bind_streams(value)
            state = self.ledger.state(stream_id)
            if state.get("halt_reason") in {"zero_action_limit", "seed_exhausted"}:
                raise HTTPException(409, "官方配置中止条件不允许恢复绕过")
            if state["next_slot"] >= stream["requested_slots"] and state.get("halt_reason") != "cleanup_error":
                return self.get(identifier)
            if latest:
                old = json.loads(latest["request"])
                if (budget["candidate_budget"] < old["candidate_budget"] or budget["wall_seconds"] < old["wall_seconds"]
                        or budget["candidate_wall_seconds"] != old["candidate_wall_seconds"]):
                    raise HTTPException(409, "恢复只能提高累计上限，不能更改单候选预算或重置已消耗预算")
            run_id = uuid.uuid4().hex[:16]
            run = {"id": run_id, "status": "queued", "created_at": now(), "source_kind": SOURCE,
                   "robotwin_execution_id": identifier, "robotwin_stream_id": stream_id, "benchmark_id": "robotwin",
                   "backend_id": "sapien", "task_id": stream["task_id"], "model_id": value["model_id"],
                   "purpose": "model_evaluation", "policy_id": "registered", "episodes": stream["requested_slots"],
                   "seed": 100000 * (1 + stream["eval_seed"]), "max_steps": stream["max_steps"],
                   "max_wall_seconds": min(budget["wall_seconds"], 7200), "capture_mode": "video" if value["capture"] else "none",
                   "execution_binding": {"robotwin_definition_sha256": digest(value), "runtime_sha256": stream["runtime_sha256"],
                                         "model_sha256": value["model_binding"]["identity_sha256"]},
                   "_robotwin_budget": budget, "_robotwin_resume": bool(resume)}
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run_id, "queued", run["created_at"], encode(run)))
                self.store.db.execute("INSERT INTO robotwin_stream_runs(run_id,execution_id,stream_id,created_at,request,status) VALUES(?,?,?,?,?,?)",
                                      (run_id, identifier, stream_id, run["created_at"], encode(budget), "queued"))
            self.store.log(run_id, "官方双臂配置进入串行队列；保留候选、失败及未执行位置。")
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
        value = self._load(run["robotwin_execution_id"])
        self._stream(value, run["robotwin_stream_id"])
        if run["execution_binding"]["robotwin_definition_sha256"] != digest(value):
            raise HTTPException(409, "队列运行与冻结双臂定义不符")
        self._verify(value)

    def assert_stopped(self, run_id):
        """Keep process ownership registered until both outer and model groups exit."""
        from .worker import reap_owned_processes
        with self.manager.proc_lock:
            process = self.manager.processes.get(run_id)
        if process is not None:
            self.manager.terminate(process)
        reap_owned_processes(self.manager.directory / "runs" / run_id / "processes.json")
        with self.manager.proc_lock:
            if self.manager.processes.get(run_id) is process:
                self.manager.processes.pop(run_id, None)

    def execute_environment(self, run_id):
        from .worker import reap_owned_processes
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued":
            return
        value = self._load(run["robotwin_execution_id"])
        stream = self._stream(value, run["robotwin_stream_id"])
        runtime = read_file(stream["runtime_reference"]["path"], expected=stream["runtime_reference"]["sha256"])
        if digest(runtime) != stream["runtime_sha256"]:
            raise RuntimeError("Native runtime binding digest changed")
        folder = (self.manager.directory / "runs" / run_id).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        artifacts = self.directory / "streams" / stream["stream_id"]
        artifacts.mkdir(parents=True, exist_ok=True)
        budget = run["_robotwin_budget"]
        request = {"schema": "robotwin-configuration-request.v1", "run_id": run_id,
                   "plan_path": value["plan_reference"]["path"], "plan_sha256": value["plan_sha256"],
                   "configuration_id": stream["configuration_id"], "eval_seed": stream["eval_seed"],
                   "requested_slots": stream["requested_slots"], "ledger_path": str(self.database), "stream_id": stream["stream_id"],
                   "runtime_identity": runtime, "model_binding_path": value["model_reference"]["path"],
                   "model_sha256": value["model_binding"]["identity_sha256"], "model_python": value["model_binding"]["model_python"],
                   "output_root": str(artifacts), "run_output": str(folder), "max_candidates": budget["candidate_budget"],
                   "max_wall_seconds": budget["wall_seconds"], "candidate_wall_seconds": budget["candidate_wall_seconds"],
                   "invocation_wall_seconds": run["max_wall_seconds"], "capture": value["capture"],
                   "resume": run["_robotwin_resume"], "lease_fds": list(self.manager.execution_fds(run_id))}
        atomic_json(folder / "request-private.json", request)
        atomic_json(folder / "spec.json", {key: run[key] for key in ("source_kind", "robotwin_execution_id", "robotwin_stream_id", "task_id", "model_id")})
        process = None
        with (folder / "worker.log").open("ab") as log:
            try:
                with self.manager.proc_lock:
                    if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                        return
                    self.store.update(run_id, status="running", started_at=now())
                    process = subprocess.Popen([value["model_binding"]["native_python"], "-u", "-m", "local_platform.robotwin_execution.worker",
                        "--request", str(folder / "request-private.json"), "--parent-pid", str(os.getpid())], cwd=ROOT,
                        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "SIM_PLATFORM_FFMPEG": self.ffmpeg}, stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True, pass_fds=tuple(request["lease_fds"]))
                    self.manager.processes[run_id] = process
                deadline = time.monotonic() + run["max_wall_seconds"] + 30
                while process.poll() is None:
                    if self.manager.stop.is_set() or self.store.get(run_id)["status"] == "cancelled" or time.monotonic() > deadline:
                        self.manager.terminate(process)
                        break
                    time.sleep(.1)
            finally:
                self.assert_stopped(run_id)
        if self.store.get(run_id)["status"] == "cancelled":
            return
        if process is None or process.returncode not in {0, 1}:
            raise RuntimeError("RoboTwin worker exited without a successful result publication")
        result = read_file(folder / "result.json", maximum=4 * 1024**2)
        for key, expected in {"schema": "robotwin-configuration-result.v1", "run_id": run_id,
                              "stream_id": stream["stream_id"], "plan_sha256": value["plan_sha256"],
                              "runtime_sha256": stream["runtime_sha256"], "model_sha256": value["model_binding"]["identity_sha256"],
                              "requested_slots": stream["requested_slots"], "official_denominator": 100,
                              "configuration_id": stream["configuration_id"], "eval_seed": stream["eval_seed"],
                              "official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED"}.items():
            if result.get(key) != expected:
                raise RuntimeError("Worker result differs from frozen " + key)
        state = self.ledger.state(stream["stream_id"])
        if result.get("state") != state:
            raise RuntimeError("Worker result differs from durable admission state")
        slots = self.ledger.slots(stream["stream_id"])
        expected_summary = {"completed_slots": len(slots), "successes": sum(item["success"] for item in slots),
                            "missing_official_slots": 100 - len(slots)}
        if result.get("slots") != slots or result.get("summary") != expected_summary:
            raise RuntimeError("Worker summary differs from durable scored slots")
        if result.get("execution_status") not in {"completed", "halted", "cancelled", "budget_exhausted"}:
            raise RuntimeError("Worker returned an unregistered execution status")
        # The worker publishes registered partial outcomes before exiting 1.
        # Their evidence must pass the same frozen-identity and ledger checks.
        expected_exit = 0 if result["execution_status"] == "completed" else 1
        if process.returncode != expected_exit:
            raise RuntimeError("Worker exit code differs from published execution status")
        completed = (result["execution_status"] == "completed" and state["next_slot"] >= stream["requested_slots"]
                     and state["status"] in {"ready", "complete"} and not state.get("halt_reason"))
        if result["execution_status"] == "completed" and not completed:
            raise RuntimeError("Worker completion differs from durable requested-slot coverage")
        self.manager.execution_fds(run_id)  # Fence publication after process cleanup.
        self.store.update(run_id, status="succeeded" if completed else "failed", finished_at=now(), result=result,
                          error=None if completed else "双臂配置尚未完成：" + str(result.get("execution_status")))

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
