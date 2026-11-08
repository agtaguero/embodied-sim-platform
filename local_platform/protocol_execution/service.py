"""Immutable protocol bindings and a durable case ledger on the existing queue.

A completed native episode, including physical failure, is final. Only execution
errors and cancellation create a new attempt. SQLite triggers retain terminal
results independently of the user-deletable run rows and media directories.
"""
from copy import deepcopy
import hashlib
import json
import os
import subprocess
import threading
import time
import uuid

from fastapi import HTTPException

from ..evaluation_protocols import digest, ProtocolError
from ..model_control import atomic_json, bounded_json, now
from ..model_profiles import native_execution_requirement
from ..protocol_plans.service import encoded
from ..vla.catalog import MODELS as VLA_MODELS
from .bindings import ProtocolExecutionBindings, ROOT, SUPPORTED_PROTOCOLS, implementation_identity
from .contract import execution_conditions, seed_binding, reference_scope, REFERENCE_PROFILE, BENCHMARK_PROFILE
from .models import ExecutionCreate
from .capture import capture_mode

SOURCE = "protocol_cases"
TERMINAL = {"succeeded", "failed", "cancelled"}


class ProtocolExecutionService:
    def __init__(self, manager, plans):
        self.manager, self.store, self.plans = manager, manager.store, plans
        self.bindings = ProtocolExecutionBindings(manager)
        self.lock = threading.RLock()
        self.directory = manager.directory / "protocol-executions"
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.store.lock, self.store.db:
            self.store.db.executescript("""
                CREATE TABLE IF NOT EXISTS protocol_executions (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, model_id TEXT NOT NULL,
                    capture INTEGER NOT NULL, identity_sha256 TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                    document TEXT NOT NULL, sha256 TEXT NOT NULL, started INTEGER NOT NULL DEFAULT 0,
                    CHECK(capture IN (0,1)));
                CREATE TABLE IF NOT EXISTS protocol_execution_keys (
                    key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL,
                    execution_id TEXT NOT NULL REFERENCES protocol_executions(id));
                CREATE TABLE IF NOT EXISTS protocol_case_attempts (
                    execution_id TEXT NOT NULL REFERENCES protocol_executions(id),
                    case_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    run_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    result TEXT, error TEXT, run_deleted INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(execution_id, case_id, ordinal));
                CREATE TRIGGER IF NOT EXISTS protocol_attempt_update AFTER UPDATE ON runs
                WHEN json_extract(NEW.payload,'$.source_kind')='protocol_cases'
                BEGIN
                    UPDATE protocol_case_attempts SET status=NEW.status,
                        started_at=json_extract(NEW.payload,'$.started_at'),
                        finished_at=json_extract(NEW.payload,'$.finished_at'),
                        result=json_extract(NEW.payload,'$.result'), error=json_extract(NEW.payload,'$.error')
                    WHERE run_id=NEW.id;
                END;
                CREATE TRIGGER IF NOT EXISTS protocol_attempt_delete AFTER DELETE ON runs
                WHEN json_extract(OLD.payload,'$.source_kind')='protocol_cases'
                BEGIN
                    UPDATE protocol_case_attempts SET run_deleted=1 WHERE run_id=OLD.id;
                END;
            """)
        from .task_service import initialize
        initialize(self)

    def _load(self, identifier):
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM protocol_executions WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "协议执行绑定不存在")
        value = json.loads(row["document"])
        if digest(value) != row["sha256"] or value.get("id") != identifier:
            raise HTTPException(409, "冻结执行绑定摘要已改变")
        return value, bool(row["started"])

    def _build(self, request):
        request = ExecutionCreate.model_validate(request).model_dump()
        record = self.plans.get(request["plan_id"], full=True)
        plan = record["plan"]
        reasons = []
        if record["archived"]:
            reasons.append("已归档的协议计划不可执行")
        if record["binding"]["catalog_status"] != "current" or record["binding"]["planner_status"] != "current":
            reasons.append("协议目录或计划实现身份已变化")
        profile_id = plan["protocol"]["id"]
        if profile_id not in SUPPORTED_PROTOCOLS:
            reasons.append("当前仅支持固定 LIBERO reference 和 platform-adapter 档案")
        model = self.manager.models.model(request["model_id"])
        if profile_id == BENCHMARK_PROFILE and model.get("model_kind") != "vision_language_action":
            reasons.append("基准串行协议需要已验证的任务会话生命周期；外部策略暂未适配此生命周期")
        fixed_model, runtime = None, None
        if model.get("status") != "READY" or model.get("model_kind") not in {"vision_language_action", "external_policy_v2"}:
            reasons.append("协议执行需要已验证的 READY VLA 模型")
        elif not reasons:
            try:
                fixed_model = self.manager.models.evaluation_binding(request["model_id"])
                runtime = self.bindings.runtime()
                reasons.extend(self.bindings.source_reasons(record, runtime))
            except (HTTPException, ProtocolError, OSError, ValueError) as exc:
                reasons.append(str(getattr(exc, "detail", exc)))
        configurations = {item["id"]: item for item in plan["configurations"]}
        admission = {}
        for identifier, configuration in configurations.items():
            blocked = list(reasons)
            if not blocked:
                blocked.extend(self.bindings.configuration_reasons(configuration, runtime, profile_id))
            admission[identifier] = {"reasons": blocked}
        # Validate the exact saved case conditions while retaining every original case.
        checked, case_admission = set(), {}
        for case in plan["cases"]:
            item = admission[case["configuration_id"]]
            if item["reasons"]:
                continue
            try:
                execution_conditions(case, configurations[case["configuration_id"]], profile_id, request["reference_seed"])
            except (ValueError, KeyError, TypeError) as exc:
                case_admission[case["case_id"]] = [str(exc)]
                continue
            if case["configuration_id"] in checked:
                continue
            checked.add(case["configuration_id"])
            try:
                self.bindings.policy(model, fixed_model, configurations[case["configuration_id"]], case,
                                     profile_id, request["reference_seed"])
            except (ValueError, KeyError, TypeError) as exc:
                item["reasons"].append(str(exc))
        model_fields = ("id", "algorithm", "model_kind", "status")
        if model.get("model_kind") == "external_policy_v2":
            # Every queued case rebuilds its binding from this frozen snapshot.
            # External release semantics live in the descriptor, not an alias.
            model_fields += ("descriptor", "content_sha256")
        return {"schema_version": "protocol-execution-binding.v1", "source_kind": SOURCE,
                "request": request, "plan_id": record["id"], "plan_name": record["name"],
                "model_id": request["model_id"], "model_name": model.get("name", request["model_id"]),
                "capture": request["capture"], "capture_mode": request["capture_mode"], "plan": plan,
                "protocol_snapshot": record["protocol_snapshot"], "planner_sha256": record["provenance"]["planner_sha256"],
                "model": {key: deepcopy(model.get(key)) for key in model_fields},
                "fixed_model": fixed_model, "runtime": runtime, "admission": admission, "case_admission": case_admission,
                "implementation_sha256": implementation_identity()}

    def _verify(self, value):
        fresh = self._build(value["request"])
        fixed = {key: item for key, item in value.items() if key not in {"id", "created_at"}}
        if fresh != fixed:
            raise HTTPException(409, "协议、模型、来源文件、原生环境或执行实现身份已变化；禁止复用旧绑定执行或恢复")

    @staticmethod
    def _case_reasons(value, case):
        return value["admission"][case["configuration_id"]]["reasons"] + value.get("case_admission", {}).get(case["case_id"], [])

    @staticmethod
    def _comparison_scope(plan):
        if plan["protocol"]["id"] == BENCHMARK_PROFILE:
            return "benchmark_serial_saved_protocol_cases"
        return "reference_saved_protocol_cases" if plan["protocol"]["id"] == REFERENCE_PROFILE else "custom_saved_protocol_cases"

    @staticmethod
    def _brief(value):
        plan = value["plan"]
        reasons = list(dict.fromkeys(reason for case in plan["cases"] for reason in ProtocolExecutionService._case_reasons(value, case)))
        blocked = sum(bool(ProtocolExecutionService._case_reasons(value, case)) for case in plan["cases"])
        return {key: value[key] for key in ("plan_id", "plan_name", "model_id", "model_name", "capture", "source_kind")} | {
            **{key: value[key] for key in ("id", "created_at") if key in value},
            "protocol": deepcopy(plan["protocol"]), "plan_sha256": plan["sha256"],
            "case_set_sha256": plan["case_set_sha256"], "classification": plan["classification"],
            "reference_seed": value["request"].get("reference_seed"),
            "capture_mode": capture_mode(value),
            **reference_scope(plan["protocol"]["id"]),
            "denominators": {key: plan[key] for key in ("protocol_expected_cases", "reference_selected_cases",
                "requested_cases", "effective_case_denominator", "requested_base_tasks", "selected_configurations")},
            "requested_cases": plan["requested_cases"], "effective_case_denominator": plan["effective_case_denominator"],
            "runnable_cases": len(plan["cases"]) - blocked, "blocked_cases": blocked,
            "status": "BLOCKED" if blocked else "READY", "reasons": reasons,
            "execution_available": blocked < len(plan["cases"]), "official_benchmark_score": False,
            "official_score_available": False, "comparison_scope": ProtocolExecutionService._comparison_scope(plan),
            "execution_mode": "persistent_task_session" if plan["protocol"]["id"] == BENCHMARK_PROFILE else "local_serial_queue",
            "metadata_plan_preserved": True}

    def preview(self, request):
        return self._brief(self._build(request))

    def options(self, plan_id=None):
        if plan_id:
            self.plans.get(plan_id)
        return {"models": [{key: model.get(key) for key in ("id", "name", "algorithm", "model_kind", "status", "family_name", "version", "readiness_scope", "weights_attestation", "execution_profile", "io_profile_id")}
                            for model in self.manager.models.list()
                            if model.get("algorithm") in VLA_MODELS
                            and model.get("status") == "READY" and model.get("model_kind") in {"vision_language_action", "external_policy_v2"}
                            and native_execution_requirement(model) is None],
                "executions": self.list(plan_id=plan_id)["items"] if plan_id else [],
                "supported_protocol_ids": list(SUPPORTED_PROTOCOLS), "defaults": {"capture": True, "capture_mode": "video"},
                "source_kind": SOURCE, "official_benchmark_score": False, "execution_mode": "local_serial_queue"}

    def create(self, request, key=None, *, _prepared=None):
        request = ExecutionCreate.model_validate(request).model_dump()
        self.plans._key(key)
        # Preview/none retain legacy boolean idempotency keys. Only actual video
        # changes that identity; omitted optional seeds retain their old meaning.
        request_sha = digest({key: value for key, value in request.items()
                              if (key != "reference_seed" or value is not None)
                              and (key != "capture_mode" or value == "video")})
        with self.lock:
            with self.store.lock:
                prior_key = self.store.db.execute("SELECT * FROM protocol_execution_keys WHERE key=?", (key,)).fetchone() if key else None
            if prior_key and prior_key["request_sha256"] != request_sha:
                raise HTTPException(409, "同一幂等键不能冻结不同执行绑定")
            if prior_key:
                return self.get(prior_key["execution_id"])
            if self.plans.get(request["plan_id"])["archived"]:
                raise HTTPException(409, "已归档的协议计划不可创建新的执行绑定")
            value = self._build(request) if _prepared is None else _prepared
            identity_sha = digest(value)
            with self.store.lock:
                old = self.store.db.execute("SELECT id FROM protocol_executions WHERE identity_sha256=?", (identity_sha,)).fetchone()
            if old:
                if key:
                    with self.store.lock, self.store.db:
                        self.store.db.execute("INSERT INTO protocol_execution_keys VALUES(?,?,?)", (key, request_sha, old["id"]))
                return self.get(old["id"])
            value.update(id="pe-" + uuid.uuid4().hex, created_at=now())
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO protocol_executions VALUES(?,?,?,?,?,?,?,?,0)",
                    (value["id"], value["plan_id"], value["model_id"], int(value["capture"]), identity_sha,
                     value["created_at"], encoded(value), digest(value)))
                if key:
                    self.store.db.execute("INSERT INTO protocol_execution_keys VALUES(?,?,?)", (key, request_sha, value["id"]))
            return self.get(value["id"])

    def _attempts(self, identifier, *, results=True, case_ids=None):
        columns = "execution_id,case_id,ordinal,run_id,status,created_at,started_at,finished_at,error,run_deleted"
        if results:
            # Full results survive run deletion in SQLite. List/detail pages use
            # compact metrics and provenance; renders are read via run reports.
            columns += ",json_object('execution_status',json_extract(result,'$.execution_status')," \
                "'success',json_extract(result,'$.success'),'summary',json_extract(result,'$.summary')," \
                "'case_id',json_extract(result,'$.case_id'),'plan_sha256',json_extract(result,'$.plan_sha256')," \
                "'episodes',json_array(json_object('outcome',json_extract(result,'$.episodes[0].outcome')," \
                "'success',json_extract(result,'$.episodes[0].success'),'steps',json_extract(result,'$.episodes[0].steps')," \
                "'termination',json_extract(result,'$.episodes[0].termination')))) AS result"
        where, parameters = "execution_id=?", [identifier]
        if case_ids is not None:
            if not case_ids:
                return {}
            where += " AND case_id IN (" + ",".join("?" for _ in case_ids) + ")"
            parameters.extend(case_ids)
        with self.store.lock:
            rows = self.store.db.execute(f"SELECT {columns} FROM protocol_case_attempts WHERE {where} ORDER BY ordinal", parameters).fetchall()
        result = {}
        for row in rows:
            item = dict(row)
            if results:
                item["result"] = json.loads(item["result"]) if item["result"] else None
                if item["result"] and item["result"]["execution_status"] is None:
                    item["result"] = None
            item["run_deleted"] = bool(item["run_deleted"])
            result.setdefault(item["case_id"], []).append(item)
        return result

    def get(self, identifier):
        value, started = self._load(identifier)
        result = self._brief(value)
        attempts = self._attempts(identifier, results=False)
        latest = [items[-1] for items in attempts.values()]
        counts = {status: sum(item["status"] == status for item in latest) for status in (*TERMINAL, "queued", "running")}
        # Read only the boolean success field; status/list responses never carry large result/media payloads.
        with self.store.lock:
            successes = self.store.db.execute("""SELECT COUNT(*) FROM protocol_case_attempts a WHERE execution_id=? AND status='succeeded'
                AND json_extract(result,'$.episodes[0].success')=1 AND ordinal=(SELECT MAX(ordinal) FROM protocol_case_attempts b
                WHERE a.execution_id=b.execution_id AND a.case_id=b.case_id)""", (identifier,)).fetchone()[0]
        denominator = result["effective_case_denominator"]
        completed, finished = counts["succeeded"], sum(counts[key] for key in TERMINAL)
        if started:
            result["status"] = ("running" if counts["running"] else "queued" if counts["queued"] else
                "cancelled" if counts["cancelled"] else "failed" if counts["failed"] else
                "BLOCKED" if result["blocked_cases"] else "succeeded")
        result.update(started=started, counts=counts, results_complete=completed == denominator,
            progress={"completed_cases": completed, "finished_cases": finished, "successes": successes,
                "denominator": denominator, "coverage": completed / denominator,
                "success_rate": successes / denominator if completed == denominator else None},
            can_resume=started and not counts["queued"] and not counts["running"] and bool(counts["failed"] + counts["cancelled"]))
        if value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE and started:
            from .task_service import controller_summary
            tasks = controller_summary(self, identifier)
            result["task_sessions"] = tasks
            if tasks["active"]:
                result.update(status="running", can_resume=False, results_complete=False)
            elif tasks["errors"]:
                result.update(status="failed" if tasks["counts"]["failed"] else "cancelled",
                              can_resume=True, results_complete=False)
            else:
                result["results_complete"] = completed == denominator and tasks["complete"]
            if not result["results_complete"]:
                result["progress"]["success_rate"] = None
        return result

    def list(self, *, plan_id=None, offset=0, limit=50):
        self.plans._page(offset, limit, 100)
        where, args = (" WHERE plan_id=?", [plan_id]) if plan_id else ("", [])
        with self.store.lock:
            total = self.store.db.execute("SELECT COUNT(*) FROM protocol_executions" + where, args).fetchone()[0]
            rows = self.store.db.execute("SELECT id FROM protocol_executions" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"items": [self.get(row["id"]) for row in rows], "total": total, "offset": offset, "limit": limit}

    def cases(self, identifier, *, offset=0, limit=100):
        self.plans._page(offset, limit, 200)
        value, _ = self._load(identifier)
        page = value["plan"]["cases"][offset:offset + limit]
        attempts = self._attempts(identifier, case_ids=[case["case_id"] for case in page])
        items = []
        for case in page:
            history = attempts.get(case["case_id"], [])
            latest = history[-1] if history else {}
            reasons = self._case_reasons(value, case)
            try:
                bound_seed = seed_binding(case, value["plan"]["protocol"]["id"], value["request"].get("reference_seed"))
            except ValueError:
                bound_seed = None
            items.append(dict(deepcopy(case), metadata_status=case["status"],
                execution_seed_binding=bound_seed,
                status=latest.get("status", "BLOCKED" if reasons else "READY"),
                blockers=[{"code": "execution_admission", "detail": reason} for reason in reasons],
                attempts=history, run_id=latest.get("run_id"), run_deleted=latest.get("run_deleted", False),
                result=latest.get("result"), error=latest.get("error")))
        return {"items": items, "total": len(value["plan"]["cases"]), "offset": offset, "limit": limit,
                "effective_case_denominator": value["plan"]["effective_case_denominator"]}

    def case(self, identifier, case_id):
        value, _ = self._load(identifier)
        index = next((index for index, case in enumerate(value["plan"]["cases"]) if case["case_id"] == case_id), None)
        if index is None:
            raise HTTPException(404, "冻结协议案例不存在")
        result = self.cases(identifier, offset=index, limit=1)["items"][0]
        with self.store.lock:
            latest = self.store.db.execute("SELECT result FROM protocol_case_attempts WHERE execution_id=? AND case_id=? ORDER BY ordinal DESC LIMIT 1",
                (identifier, case_id)).fetchone()
        result["result"] = json.loads(latest["result"]) if latest and latest["result"] else None
        result["run_artifacts_available"] = result["run_id"] is not None and not result["run_deleted"]
        return result

    def _new_run(self, value, case, *, binding_sha256=None):
        configuration = next(item for item in value["plan"]["configurations"] if item["id"] == case["configuration_id"])
        policy = self.bindings.policy(value["model"], value["fixed_model"], configuration, case,
                                     value["plan"]["protocol"]["id"], value["request"].get("reference_seed"))
        runtime = value["runtime"]
        binding = {key: deepcopy(runtime[key]) for key in ("python", "python_version", "versions", "source_path", "runtime_identity")}
        binding.update(policy=policy, protocol_plan_sha256=value["plan"]["sha256"],
                       protocol_execution_sha256=binding_sha256 or digest(value), implementation_sha256=value["implementation_sha256"])
        return dict(id=uuid.uuid4().hex[:16], source_kind=SOURCE, protocol_execution_id=value["id"],
            protocol_plan_id=value["plan_id"], protocol_case_id=case["case_id"],
            benchmark_id="libero", task_id=case["task_id"], backend_id="mujoco", model_id=value["model_id"],
            purpose="model_evaluation", policy_id="registered_model", episodes=1,
            seed=policy["protocol"]["seed"], init_state_index=case["scenario"]["init_state_index"],
            max_steps=configuration["max_steps"], max_wall_seconds=7200,
            capture_mode=capture_mode(value), official_benchmark_score=False,
            comparison_scope=self._comparison_scope(value["plan"]), status="queued", created_at=now(),
            started_at=None, finished_at=None, result=None, error=None, completed_episodes=0, progress=0,
            execution_binding=binding, _runtime_config=self.manager.config(), _policy_epoch=uuid.uuid4().hex)

    def _enqueue(self, value, cases, attempts):
        if value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE:
            from .task_service import enqueue
            return enqueue(self, value, cases, attempts)
        binding_sha256 = digest(value)
        runs = [self._new_run(value, case, binding_sha256=binding_sha256) for case in cases]
        with self.store.lock, self.store.db:
            for run in runs:
                ordinal = len(attempts.get(run["protocol_case_id"], [])) + 1
                self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], run["status"], run["created_at"], encoded(run)))
                self.store.db.execute("INSERT INTO protocol_case_attempts(execution_id,case_id,ordinal,run_id,status,created_at) VALUES(?,?,?,?,?,?)",
                    (value["id"], run["protocol_case_id"], ordinal, run["id"], "queued", run["created_at"]))
            self.store.db.execute("UPDATE protocol_executions SET started=1 WHERE id=?", (value["id"],))
        for run in runs:
            self.store.log(run["id"], "保存的 LIBERO 案例已进入现有串行队列；保留冻结协议条件和分母，不是官方成绩。")
            self.manager.queue.put(run["id"])
        return self.get(value["id"])

    def execute(self, identifier, *, _preflight=None):
        with self.lock, self.manager.proc_lock:
            value, started = self._load(identifier)
            if _preflight is not None:
                _preflight.check(value)
            if started:
                return self.get(identifier)
            if _preflight is None:
                self._verify(value)
            cases = [case for case in value["plan"]["cases"] if not self._case_reasons(value, case)]
            if not cases:
                raise HTTPException(409, "执行绑定全部案例均被阻塞；原始分母保留")
            return self._enqueue(value, cases, {})

    def resume(self, identifier, *, _preflight=None):
        with self.lock, self.manager.proc_lock:
            value, started = self._load(identifier)
            if _preflight is not None:
                _preflight.check(value)
            from .task_service import live_controllers
            if live_controllers(self, identifier):
                raise HTTPException(409, "基准任务会话仍在执行或清理，不能恢复")
            if not started:
                return self.execute(identifier, _preflight=_preflight)
            attempts = self._attempts(identifier, results=False)
            if any(item["status"] not in TERMINAL or item["run_id"] in self.manager.executing or
                   item["run_id"] in self.manager.processes or item["run_id"] in self.manager.policy_processes
                   for history in attempts.values() for item in history):
                raise HTTPException(409, "案例仍在执行或清理，不能恢复")
            if _preflight is None:
                self._verify(value)
            cases = [case for case in value["plan"]["cases"] if attempts.get(case["case_id"]) and
                     attempts[case["case_id"]][-1]["status"] in {"failed", "cancelled"}]
            from .task_service import controller_summary
            retry_controller = value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE and controller_summary(self, identifier)["errors"]
            return self._enqueue(value, cases, attempts) if cases or retry_controller else self.get(identifier)

    def cancel(self, identifier):
        with self.lock:
            self._load(identifier)
            from .task_service import cancel_controllers
            cancel_controllers(self, identifier)
            for history in self._attempts(identifier, results=False).values():
                latest = history[-1]
                if latest["status"] not in TERMINAL:
                    self.manager.cancel(latest["run_id"])
            return self.get(identifier)

    def prepare_run(self, run_id):
        run = self.store.get(run_id, private=True)
        if run.get("protocol_task_controller_id"):
            raise HTTPException(409, "基准回合由任务会话执行，禁止单独启动子回合")
        value, _ = self._load(run["protocol_execution_id"])
        self._verify(value)
        if run.get("protocol_task_controller"):
            from .task_service import validate_controller
            validate_controller(self, run, value)
        if run["execution_binding"]["protocol_execution_sha256"] != digest(value):
            raise HTTPException(409, "运行与冻结协议执行绑定不一致")
        case = next((case for case in value["plan"]["cases"] if case["case_id"] == run["protocol_case_id"]), None)
        if case is None or self._case_reasons(value, case):
            raise HTTPException(409, "运行案例不属于可执行的冻结集合")
        expected = self._new_run(value, case)
        for field in ("execution_binding", "seed", "init_state_index", "max_steps", "capture_mode", "model_id"):
            if run[field] != expected[field]:
                raise HTTPException(409, "运行条件与保存的案例不一致")

    def _plan_path(self, value):
        directory = self.directory / value["id"]
        directory.mkdir(exist_ok=True)
        path = directory / "plan.json"
        raw = encoded(value["plan"]).encode()
        if directory.is_symlink() or path.is_symlink():
            raise RuntimeError("冻结计划路径不可为符号链接")
        if path.exists():
            if path.read_bytes() != raw:
                raise RuntimeError("持久冻结计划文件已改变")
        else:
            with path.open("xb") as stream:
                stream.write(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def execute_environment(self, run_id, policy_config):
        run = self.store.get(run_id, private=True)
        if run.get("protocol_task_controller"):
            from .task_service import execute_environment
            return execute_environment(self, run_id, policy_config)
        if run["status"] != "queued" or not policy_config:
            return
        value, _ = self._load(run["protocol_execution_id"])
        if implementation_identity() != value["implementation_sha256"]:
            raise RuntimeError("排队期间协议执行实现身份变化")
        directory = self.manager.directory / "runs" / run_id
        directory.mkdir(parents=True, exist_ok=True)
        path, raw_sha = self._plan_path(value)
        request = {"schema_version": "libero-protocol-execution-request.v1", "frozen_plan_path": str(path.resolve()),
            "frozen_plan_sha256": raw_sha, "case_id": run["protocol_case_id"],
            "source_path": value["runtime"]["source_path"], "runtime_identity": value["runtime"]["runtime_identity"],
            "reference_seed": value["request"].get("reference_seed"),
            "policy_config": bounded_json(policy_config, 2 * 1024**2),
            "integration_plan": run["execution_binding"]["policy"]["integration_plan"],
            "max_wall_seconds": run["max_wall_seconds"], "capture": value["capture"],
            "capture_mode": capture_mode(value), "output_dir": str(directory.resolve())}
        atomic_json(directory / "request-private.json", request)
        atomic_json(directory / "spec.json", {key: run[key] for key in ("protocol_execution_id", "protocol_plan_id", "protocol_case_id",
            "source_kind", "benchmark_id", "task_id", "model_id", "episodes", "seed", "init_state_index", "max_steps", "capture_mode")})
        env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
                   PYTHONUNBUFFERED="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", MUJOCO_GL="egl")
        if run["capture_mode"] == "video":
            import imageio_ffmpeg
            env["SIM_PLATFORM_FFMPEG"] = imageio_ffmpeg.get_ffmpeg_exe()
        with (directory / "worker.log").open("w") as log:
            with self.manager.proc_lock:
                if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                    return
                self.store.update(run_id, status="running", started_at=now())
                process = subprocess.Popen([value["runtime"]["python"], "-u", "-m", "local_platform.protocol_execution.worker",
                    "--request", str(directory / "request-private.json"), "--output-dir", str(directory)],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    pass_fds=getattr(self.manager, "execution_fds", lambda _id: ())(run_id))
                self.manager.processes[run_id] = process
            try:
                deadline = time.monotonic() + run["max_wall_seconds"] + 10
                while process.poll() is None:
                    if self.manager.stop.is_set() or self.store.get(run_id)["status"] in TERMINAL:
                        return
                    if time.monotonic() > deadline:
                        raise RuntimeError("协议案例执行超过墙钟预算")
                    time.sleep(.1)
                if self.store.get(run_id)["status"] in TERMINAL:
                    return
                result = bounded_json(directory / "result.json", 4 * 1024**2)
                if implementation_identity() != value["implementation_sha256"]:
                    raise RuntimeError("执行期间协议执行实现身份变化")
                self.validate_result(result, run, value, directory)
                failed = result["execution_status"] != "completed"
                if process.returncode and not failed:
                    raise RuntimeError("协议执行器异常退出，不能采信完成结果")
                getattr(self.manager, "execution_fds", lambda _id: ())(run_id)
                self.store.update(run_id, status="failed" if failed else "succeeded", finished_at=now(), progress=1,
                    completed_episodes=0 if failed else 1, result=result,
                    error=json.dumps(result["episodes"][0].get("error"), ensure_ascii=False) if failed else None)
            finally:
                self.manager.terminate(process)
                with self.manager.proc_lock:
                    self.manager.processes.pop(run_id, None)

    @staticmethod
    def validate_result(result, run, value, directory=None):
        if (result.get("schema_version") != "libero-protocol-execution-result.v1"
                or result.get("runtime_identity") != value["runtime"]["runtime_identity"]
                or result.get("plan_sha256") != value["plan"]["sha256"]
                or result.get("case_id") != run["protocol_case_id"]
                or result.get("execution_status") not in {"completed", "failed"}):
            raise RuntimeError("案例结果与冻结身份不一致")
        episodes = result.get("episodes")
        if not isinstance(episodes, list) or len(episodes) != 1:
            raise RuntimeError("每次运行必须只覆盖一个冻结案例")
        episode = episodes[0]
        case = next(item for item in value["plan"]["cases"] if item["case_id"] == run["protocol_case_id"])
        if result.get("configuration_id") != case["configuration_id"]:
            raise RuntimeError("结果配置身份与冻结案例不一致")
        bound_seed = seed_binding(case, value["plan"]["protocol"]["id"], value["request"].get("reference_seed"))
        if (episode.get("case_id") != case["case_id"] or episode.get("seed") != bound_seed["policy_seed"]
                or episode.get("policy_seed") != bound_seed["policy_seed"] or episode.get("execution_seed_binding") != bound_seed
                or episode.get("init_state_index") != case["scenario"]["init_state_index"]):
            raise RuntimeError("结果案例、种子或保存初态与冻结案例不一致")
        if (type(episode.get("steps")) is not int or not 0 <= episode["steps"] <= run["max_steps"]
                or type(episode.get("success")) is not bool):
            raise RuntimeError("案例结果步数或成功字段无效")
        if result["execution_status"] == "completed" and episode.get("outcome") not in {"SUCCESS", "TASK_FAILURE"}:
            raise RuntimeError("完成案例必须给出原生任务结果")
        if result["execution_status"] == "failed" and episode["success"]:
            raise RuntimeError("执行异常不能计为任务成功")
        configuration = next(item for item in value["plan"]["configurations"] if item["id"] == case["configuration_id"])
        policy = run["execution_binding"]["policy"]
        provenance = result.get("provenance", {})
        expected_provenance = {key: policy[key] for key in ("model_id", "model_manifest_sha256", "weights_sha256")}
        expected_provenance.update(policy_epoch=run["_policy_epoch"],
            integration_plan_sha256=policy["integration_plan"]["sha256"], plan_sha256=value["plan"]["sha256"],
            protocol_sha256=value["plan"]["protocol"]["sha256"], configuration_sha256=case["configuration_sha256"],
            case_set_sha256=value["plan"]["case_set_sha256"], policy_process_separation=True)
        if any(provenance.get(key) != expected for key, expected in expected_provenance.items()):
            raise RuntimeError("案例结果缺少匹配的模型、协议或策略进程证据")
        if (result.get("official_benchmark_score") is not False or result.get("official_score_available") is not False
                or result.get("classification") != value["plan"]["classification"] or result.get("success") is not episode["success"]
                or result.get("capture") is not value["capture"] or result.get("capture_mode") != capture_mode(value)
                or result.get("frozen_case") != case
                or result.get("frozen_configuration") != configuration or result.get("policy_protocol") != policy["protocol"]
                or result.get("integration_plan") != policy["integration_plan"]
                or episode.get("initial_state_file_sha256") != case["scenario"]["initial_state_file_sha256"]
                or episode.get("task_definition_sha256") != configuration["task_definition"]["sha256"]):
            raise RuntimeError("案例结果条件或来源摘要不一致")
        if any(result.get(key) != expected for key, expected in reference_scope(value["plan"]["protocol"]["id"]).items()):
            raise RuntimeError("案例参考管线差异说明不一致")
        if (episode.get("execution_status") != result["execution_status"]
                or episode["success"] != (episode.get("outcome") == "SUCCESS")
                or (episode["success"] and episode.get("native_success") is not True)):
            raise RuntimeError("案例原生成功证据或执行状态不一致")
        if result["execution_status"] == "completed":
            if value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE and result.get("policy_actions_replayed") is not False:
                raise RuntimeError("已完成前缀重放不能发布为新的计分案例")
            from .contract import validate_warmup_evidence, validate_reference_states
            try:
                validate_warmup_evidence(episode, configuration)
                if value["plan"]["protocol"]["id"] in (REFERENCE_PROFILE, BENCHMARK_PROFILE):
                    validate_reference_states(episode)
                    if episode["steps"] == 0:
                        raise ValueError("Reference success must be measured after a scored control action")
            except ValueError as exc:
                raise RuntimeError("案例预热动作或时长证据不一致") from exc
        if directory is not None:
            if result["execution_status"] == "completed" and value["plan"]["protocol"]["id"] == BENCHMARK_PROFILE:
                from .rng_evidence import binding, verify
                verify(result.get("policy_rng_state"), directory,
                       binding({"model_identity": policy, "integration_plan": policy["integration_plan"]}), case["case_id"])
            from ..media_api import read_manifest
            from ..evaluation_limits import MAX_ACTION_TRACE_BYTES
            try:
                read_manifest(directory, run, require_complete=result["execution_status"] == "completed")
            except (OSError, ValueError) as exc:
                raise RuntimeError("案例媒体证据与捕获设置不一致：" + str(exc)) from exc
            trace = episode.get("trace", {})
            path = directory / str(trace.get("path", ""))
            if (path.is_symlink() or path.resolve().parent != directory.resolve() or not path.is_file()
                    or path.stat().st_size > MAX_ACTION_TRACE_BYTES):
                raise RuntimeError("案例轨迹路径无效")
            sha = hashlib.sha256()
            size, rows = 0, 0
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    sha.update(chunk)
                    size += len(chunk)
                    rows += chunk.count(b"\n")
            if (sha.hexdigest() != trace.get("sha256") or size != trace.get("size_bytes")
                    or rows != trace.get("rows") or rows != episode["steps"]):
                raise RuntimeError("案例逐步轨迹摘要或行数不一致")
            images = episode.get("images")
            if not isinstance(images, dict) or len(images) > 4 or (not value["capture"] and images):
                raise RuntimeError("案例相机证据与捕获设置不一致")
            if value["capture"] and result["execution_status"] == "completed" and set(images) != {
                    "before_agentview", "before_robot0_eye_in_hand", "after_agentview", "after_robot0_eye_in_hand"}:
                raise RuntimeError("完成案例缺少两相机前后证据")
            for image in images.values():
                path = directory / str(image.get("path", ""))
                if (path.is_symlink() or path.resolve().parent != directory.resolve() or not path.is_file()
                        or path.stat().st_size > 256 * 1024):
                    raise RuntimeError("案例相机文件路径或大小无效")
                content = path.read_bytes()
                if len(content) != image.get("size_bytes") or hashlib.sha256(content).hexdigest() != image.get("sha256"):
                    raise RuntimeError("案例相机文件摘要不一致")
        encoded(result)
