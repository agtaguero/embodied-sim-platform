"""Resource plan facade using the platform's existing queue, runs and policy owner."""
from copy import deepcopy
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import local_schema
from local_platform.native.serde import atomic_json, atomic_private_json, bounded_json, digest, now
from local_platform.integration.execution_profiles import native_execution_requirement
from ..asset_inspection.service import inspection_error
from ..resources.service import reference
from ..vla.catalog import MODELS as VLA_MODELS
from .bindings import ResourceEvaluationBindings, ROOT, implementation_identity
from .models import ResourceEvaluationRequest
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

SOURCE = "qualified_composed_instances"
TERMINAL = {"succeeded", "failed", "cancelled"}


class ResourceEvaluationService:
    def __init__(self, manager, composed):
        self.manager, self.store = manager, manager.store
        self.bindings = ResourceEvaluationBindings(composed, manager.directory, capacity=manager.compute_lock,
                                                   worker_active=self._worker_active)
        self.lock = threading.RLock()
        from local_platform.persistence.business_queue import for_capacity
        from .plan_checks import PlanChecks
        queue = for_capacity(manager.compute_lock)
        self.plan_checks = PlanChecks(self, queue) if queue is not None else None
        with self.store.lock, self.store.db:
            local_schema(self.store.db, """
                CREATE TABLE IF NOT EXISTS evaluation_plans (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS evaluation_batches (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                    payload TEXT NOT NULL, idempotency_key TEXT UNIQUE,
                    FOREIGN KEY(plan_id) REFERENCES evaluation_plans(id));
                CREATE TABLE IF NOT EXISTS resource_evaluation_archives (
                    plan_id TEXT PRIMARY KEY REFERENCES evaluation_plans(id), archived_at TEXT NOT NULL);
            """)
    def start(self):
        self.manager.compute_lock.assert_owner()
        self.bindings.leases.start()
        self._recover_pins()
        if self.plan_checks is not None:
            self.plan_checks.start()

    def close(self):
        # Manager joins evaluation workers before releasing this staging owner.
        if self.plan_checks is not None:
            self.plan_checks.close()
        self.bindings.leases.close()

    def _worker_active(self, run_id):
        with self.manager.proc_lock:
            return run_id in self.manager.processes

    def _recover_pins(self):
        """Resolve conservative cross-database pins left before/after a durable write."""
        repo = self.bindings.repo
        with repo.lock:
            owners = list(repo.db.execute("SELECT DISTINCT owner_kind,owner_id FROM resource_external_references WHERE owner_kind IN ('resource_evaluation_plan','resource_evaluation_run')"))
        for kind, owner in owners:
            table = "evaluation_plans" if kind.endswith("_plan") else "runs"
            with self.store.lock:
                exists = self.store.db.execute(f"SELECT 1 FROM {table} WHERE id=?", (owner,)).fetchone()
                archived = kind.endswith("_plan") and self.store.db.execute("SELECT 1 FROM resource_evaluation_archives WHERE plan_id=?", (owner,)).fetchone()
            if not exists or archived:
                self.bindings.release("plan" if kind.endswith("_plan") else "run", owner)

    @staticmethod
    def _key(key):
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为1至128")

    def _load(self, plan_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT payload FROM evaluation_plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise HTTPException(404, "固定实例评估计划不存在")
        value = json.loads(row[0])
        if value.get("source_kind") != SOURCE:
            raise HTTPException(409, "此计划不属于固定实例评估")
        if value.get("plan_sha256") != digest({k: v for k, v in value.items() if k != "plan_sha256"}):
            raise HTTPException(409, "冻结计划摘要已改变")
        return value

    def _archived(self, plan_id):
        with self.store.lock:
            return bool(self.store.db.execute("SELECT 1 FROM resource_evaluation_archives WHERE plan_id=?", (plan_id,)).fetchone())

    def get_plan(self, plan_id):
        value = self._load(plan_id)
        public = {k: v for k, v in value.items() if not k.startswith("_") and k not in {"resource_binding", "execution"}}
        public["archived"] = self._archived(plan_id)
        with self.store.lock:
            batch = self.store.db.execute("SELECT id FROM evaluation_batches WHERE plan_id=?", (plan_id,)).fetchone()
        public["batch_id"] = batch[0] if batch else None
        return public

    def options(self):
        models = [{key: model.get(key) for key in ("id", "name", "algorithm", "status", "model_kind", "execution_profile", "io_profile_id")}
                  for model in self.manager.models.list()
                  if model.get("algorithm") in VLA_MODELS
                  and model.get("status") == "READY" and model.get("model_kind") == "vision_language_action"
                  and native_execution_requirement(model) is None]
        return {"models": models, "instances": self.bindings.eligible_instances()["items"],
            "limits": {"max_instances": 16, "max_steps": 600, "max_wall_seconds": 7200},
            "defaults": {"instruction_text": "Push the cube to the goal marker.", "instruction_locale": "en", "policy_seed": 42},
            "source_kind": SOURCE, "comparison_scope": "custom_fixed_instance", "official_benchmark_score": False}

    def _build(self, request, *, check_id=None, target_sha=None):
        from .contract import build_contract
        spec = ResourceEvaluationRequest.model_validate(request)
        request = spec.model_dump(mode="json")
        model = self.manager.models.model(spec.model_id)
        if model.get("model_kind") != "vision_language_action" or model.get("status") != "READY":
            raise HTTPException(409, "固定实例评估需要已验证READY公开VLA模型")
        execution, fixed, receipt = self._execution_model(spec.model_id, check_id=check_id, target_sha=target_sha)
        resource_binding = self.bindings.freeze(request["instances"], execution)
        members, cases = [], []
        for index, item in enumerate(resource_binding["instances"]):
            if spec.max_steps > item["task"]["data"]["max_steps"]:
                raise HTTPException(422, "评估步数不能超过固定任务的上限")
            period = (item["scene"]["data"]["physics"]["timestep_seconds"] *
                      item["task"]["data"]["initialization"]["parameters"]["control_substeps"])
            try:
                contract = build_contract(max_steps=spec.max_steps, policy_seed=spec.policy_seed,
                    instruction_text=spec.instruction_text, instruction_locale=spec.instruction_locale,
                    algorithm=model["algorithm"], capture=spec.capture, control_period_seconds=period)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            case = {"case_id": item["instance"]["version_id"], "instance": reference(item["instance"]),
                "task": reference(item["task"]), "name": item["instance"]["name"],
                "snapshot_sha256": item["snapshot"]["sha256"], "seed_text": str(item["instance"]["data"]["seed"])}
            protocol = {"id": "composed-fixed-model-evaluation.v1", "benchmark_id": "custom",
                "task_id": item["task"]["version_id"], "backend_id": "mujoco", "episodes": 1,
                "max_steps": spec.max_steps, "seed": spec.policy_seed, "io_profile_id": "libero-raw-two-camera-v1",
                "kind": "CUSTOM_EXPERIMENTAL_TRANSFER", "contract_sha256": contract["sha256"],
                "case_id": case["case_id"], "snapshot_sha256": case["snapshot_sha256"], "official_benchmark_score": False}
            policy = dict(deepcopy(fixed), protocol=protocol, protocol_sha256=digest(protocol))
            binding = {"runtime_id": "composed-model-evaluation.v1", "python": execution["python"],
                "python_version": execution["python_version"], "versions": execution["versions"], "policy": policy,
                "resource_binding": self.bindings.case_binding(resource_binding, index), "frozen_contract": contract,
                "resource_evaluation_code_sha256": execution["code_sha256"]}
            if "cluster" in execution:
                binding["cluster"] = deepcopy(execution["cluster"])
            fields = {"benchmark_id": "custom", "task_id": item["task"]["version_id"], "backend_id": "mujoco",
                "policy_id": "registered_model", "model_id": spec.model_id, "purpose": "model_evaluation",
                "source_kind": SOURCE, "episodes": 1, "seed": spec.policy_seed, "max_steps": spec.max_steps,
                "max_wall_seconds": spec.max_wall_seconds, "capture_mode": "preview" if spec.capture else "none",
                "resource_case_id": case["case_id"], "official_benchmark_score": False,
                "comparison_scope": "custom_fixed_instance"}
            members.append({"spec": fields, "execution_binding": binding})
            cases.append(case)
        return {"source_kind": SOURCE, "model_id": spec.model_id, "benchmark_id": "custom", "suite": None,
            "request": request, "status": "READY", "reasons": [], "requested_tasks": len(cases),
            "runnable_tasks": len(cases), "planned_tasks": len(cases), "planned_episodes": len(cases), "excluded": [],
            "cases": cases, "transfer_profile": members[0]["execution_binding"]["frozen_contract"],
            "conditions": ["自定义固定实例迁移实验；不是官方Benchmark成绩",
                           f"模型源控制周期0.05秒；原生控制周期{period:g}秒，不重缩放时序",
                           f"模型预测分块{contract['timing']['prediction_horizon']}步，执行分块{contract['timing']['execution_horizon']}步；仅分块首步进行真实前向",
                           "夹爪固定到实例配置；模型夹爪通道明确屏蔽", "墙钟预算覆盖原生执行；策略首次加载另有独立启动预算"],
            "comparison_scope": "custom_fixed_instance", "official_benchmark_score": False,
            "resource_binding": resource_binding, "execution": execution, "_members": members,
            **({"_cloud_preflight": receipt} if receipt is not None else {})}

    def _execution_model(self, model_id, *, check_id=None, target_sha=None):
        if getattr(self.manager, "cluster_execution", None) is not None:
            from .cluster import freeze_execution
            try:
                if check_id is not None:
                    return freeze_execution(self, model_id, source=check_id, target_sha=target_sha)
                return freeze_execution(self, model_id)
            except (OSError, ValueError, RuntimeError) as exc:
                raise HTTPException(409, "目标镜像固定实例预检不可用：" + str(exc)[-1000:]) from exc
        return self.bindings.runtime(), self.manager.models.evaluation_binding(model_id), None

    def preview(self, request):
        try:
            value = self._build(request)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            fields = inspection_error(exc)
            return {"status": "BLOCKED", "reasons": [fields.pop("error")], **fields, "official_benchmark_score": False}
        return {k: v for k, v in value.items() if not k.startswith("_") and k not in {"resource_binding", "execution"}}

    def create_plan(self, request, key=None, *, check_id=None, target_sha=None):
        self._key(key)
        request = ResourceEvaluationRequest.model_validate(request).model_dump(mode="json")
        request_sha = digest({"source_kind": SOURCE, "request": request})
        if key and self.plan_checks is not None and check_id is None:
            self.plan_checks.check_key(key, digest(request))
        def previous():
            row = self.store.db.execute("SELECT id,request_sha256 FROM evaluation_plans WHERE idempotency_key=?", (key,)).fetchone()
            if row and row["request_sha256"] != request_sha:
                raise HTTPException(409, "同一幂等键不能冻结不同计划")
            return row

        if key:
            with self.store.lock, self.store.db:
                old = previous()
                if old and check_id is not None:
                    self.plan_checks.complete(self.store.db, check_id, old["id"])
            if old:
                return self.get_plan(old["id"])
        value = self._build(request, check_id=check_id, target_sha=target_sha)
        if target_sha is not None:
            from .cluster import current_target
            if current_target(self, request["model_id"]) != target_sha:
                raise HTTPException(409, "计划校验期间模型资格或目标镜像已改变")
        value.update(id=uuid.uuid4().hex[:16], created_at=now())
        value["plan_sha256"] = digest(value)
        self.bindings.pin_plan(value)
        try:
            with self.store.lock, self.store.db:
                saved = self.store.db.execute("""INSERT INTO evaluation_plans VALUES(?,?,?,?,?)
                    ON CONFLICT(idempotency_key) DO NOTHING RETURNING id""",
                    (value["id"], value["created_at"], json.dumps(value, ensure_ascii=False, allow_nan=False), key, request_sha)).fetchone()
                plan_id = saved[0] if saved else previous()["id"]
                if check_id is not None:
                    self.plan_checks.complete(self.store.db, check_id, plan_id)
        except BaseException:
            self.bindings.release("plan", value["id"])
            raise
        if saved is None:
            self.bindings.release("plan", value["id"])
        return self.get_plan(plan_id)

    def _new_run(self, plan, member, batch_id):
        binding = deepcopy(member["execution_binding"])
        return dict(member["spec"], id=uuid.uuid4().hex[:16], evaluation_plan_id=plan["id"],
            evaluation_batch_id=batch_id, status="queued", created_at=now(), started_at=None, finished_at=None,
            completed_episodes=0, progress=0, error=None, result=None, execution_binding=binding,
            _runtime_config=self.manager.config(), _policy_epoch=uuid.uuid4().hex,
            _command_prefix=[binding["python"], "-u", "-m", "local_platform.resource_evaluation.worker"],
            _expected_versions=dict(binding["versions"]))

    def _verify_plan(self, plan, *, lease=None):
        if self._archived(plan["id"]):
            raise HTTPException(409, "计划已归档，请创建新计划")
        if getattr(self.manager, "cluster_execution", None) is not None:
            if "cluster" not in plan["execution"] or "_cloud_preflight" not in plan:
                raise HTTPException(409, "本机历史计划不能用于云端执行，请重新创建目标镜像计划")
            from .cluster import verify_execution
            try:
                current, fresh, _ = verify_execution(self, plan["model_id"], plan["_cloud_preflight"])
            except (OSError, KeyError, ValueError, RuntimeError) as exc:
                raise HTTPException(409, "目标镜像预检证据不可用，请重新创建计划：" + str(exc)[-650:]) from exc
            self.bindings.verify(plan, execution=current)
        else:
            self.bindings.verify(plan, lease=lease)
            fresh = self.manager.models.evaluation_binding(plan["model_id"])
        fixed = plan["_members"][0]["execution_binding"]["policy"]
        if any(fresh[key] != fixed[key] for key in ("model_id", "model_manifest_sha256", "weights_sha256", "runtime")):
            raise HTTPException(409, "冻结模型身份变化，请创建新计划")

    def execute_plan(self, plan_id, key=None):
        self._key(key)
        with self.lock:
            with self.store.lock:
                previous = self.store.db.execute("SELECT id FROM evaluation_batches WHERE plan_id=?", (plan_id,)).fetchone()
                collision = key and self.store.db.execute("SELECT plan_id FROM evaluation_batches WHERE idempotency_key=?", (key,)).fetchone()
            if collision and collision["plan_id"] != plan_id:
                raise HTTPException(409, "同一幂等键不能执行不同计划")
            if previous:
                return self.batch(previous["id"])
            plan = self._load(plan_id)
            self._verify_plan(plan)
            identifier = uuid.uuid4().hex[:16]
            runs = [self._new_run(plan, member, identifier) for member in plan["_members"]]
            value = {"id": identifier, "plan_id": plan_id, "created_at": now(), "model_id": plan["model_id"],
                "benchmark_id": "custom", "suite": None, "source_kind": SOURCE, "run_ids": [run["id"] for run in runs],
                "requested_tasks": len(runs), "planned_tasks": len(runs), "planned_episodes": len(runs),
                "excluded": [], "plan_sha256": plan["plan_sha256"], "deleted_tasks": 0,
                "cases": [dict(case, run_id=run["id"], attempts=[run["id"]]) for case, run in zip(plan["cases"], runs)]}
            self._save_runs_and_batch(runs, value, key=key)
            return self.batch(identifier)

    def _save_runs_and_batch(self, runs, batch, *, key=None, update=False):
        pinned = []
        try:
            for run in runs:
                self.bindings.pin_run(run)
                pinned.append(run["id"])
            with self.store.lock, self.store.db:
                for run in runs:
                    self.store.db.execute("INSERT INTO runs VALUES(?,?,?,?)",
                        (run["id"], run["status"], run["created_at"], json.dumps(run, ensure_ascii=False, allow_nan=False)))
                payload = json.dumps(batch, ensure_ascii=False, allow_nan=False)
                if update:
                    self.store.db.execute("UPDATE evaluation_batches SET payload=? WHERE id=?", (payload, batch["id"]))
                else:
                    self.store.db.execute("INSERT INTO evaluation_batches VALUES(?,?,?,?,?)",
                        (batch["id"], batch["plan_id"], batch["created_at"], payload, key))
        except BaseException:
            for identifier in pinned:
                self.bindings.release("run", identifier)
            raise
        for run in runs:
            self.store.log(run["id"], "固定实例真实模型评估已入队；自定义实验，不属于官方Benchmark成绩。")
            self.manager.queue.put(run["id"])

    def _batch_record(self, batch_id):
        with self.store.lock:
            row = self.store.db.execute("SELECT payload FROM evaluation_batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise HTTPException(404, "固定实例评估批次不存在")
        value = json.loads(row[0])
        if value.get("source_kind") != SOURCE:
            raise HTTPException(409, "此批次不属于固定实例评估")
        return value

    def batch(self, batch_id):
        value = self._batch_record(batch_id)
        runs, cases = [], []
        counts = {status: 0 for status in (*TERMINAL, "queued", "running", "deleted")}
        for case in value["cases"]:
            try:
                run = self.store.get(case["run_id"])
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                run = {"id": case["run_id"], "status": "deleted", "result": None, "error": "运行记录已删除"}
            result = run.get("result") or {}
            episode = (result.get("episodes") or [{}])[0]
            counts[run["status"]] += 1
            cases.append(dict(case, status=run["status"], outcome=episode.get("outcome") or
                ("CANCELLED" if run["status"] == "cancelled" else "ENVIRONMENT_ERROR" if run["status"] == "failed" else None),
                success=episode.get("success"), error=run.get("error"), result=result or None))
            runs.append({k: v for k, v in run.items() if k not in {"execution_binding"}})
        complete = all(case["status"] in TERMINAL | {"deleted"} for case in cases)
        covered = counts["succeeded"] == value["planned_tasks"]
        status = ("cancelled" if counts["cancelled"] else "failed" if counts["failed"] or counts["deleted"] else "succeeded") if complete else (
            "queued" if counts["queued"] == value["planned_tasks"] else "running")
        score = sum(case["success"] is True for case in cases) / value["planned_tasks"] if covered else None
        return dict(value, cases=cases, runs=runs, status=status, completed_tasks=counts["succeeded"],
            failed_tasks=counts["failed"], cancelled_tasks=counts["cancelled"], deleted_tasks=counts["deleted"],
            queued_tasks=counts["queued"], running_tasks=counts["running"], completed_episodes=counts["succeeded"],
            finished_tasks=sum(counts[key] for key in TERMINAL | {"deleted"}), coverage=counts["succeeded"] / value["planned_tasks"],
            requested_coverage=counts["succeeded"] / value["requested_tasks"], results_complete=covered,
            success_rate=score, eligible_for_comparison=False, official_benchmark_score=False,
            validation_kind="model_evaluation", comparison_scope="custom_fixed_instance", full_requested_scope=covered)

    def cancel(self, batch_id):
        for identifier in self._batch_record(batch_id)["run_ids"]:
            try:
                self.manager.cancel(identifier)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
        return self.batch(batch_id)

    def resume(self, plan_id):
        with self.lock, self.manager.proc_lock:
            plan = self._load(plan_id)
            self._verify_plan(plan)
            with self.store.lock:
                row = self.store.db.execute("SELECT id FROM evaluation_batches WHERE plan_id=?", (plan_id,)).fetchone()
            if not row:
                return self.execute_plan(plan_id)
            batch = self._batch_record(row["id"])
            state = self.batch(row["id"])
            if any(case["status"] not in TERMINAL | {"deleted"} or case["run_id"] in self.manager.executing for case in state["cases"]):
                raise HTTPException(409, "批次仍在执行或清理，不能恢复")
            runs = []
            for index, case in enumerate(state["cases"]):
                # Physical task failure is a completed case, never an automatic retry target.
                if case["status"] not in {"failed", "cancelled"}:
                    continue
                run = self._new_run(plan, plan["_members"][index], batch["id"])
                batch["cases"][index]["run_id"] = run["id"]
                batch["cases"][index]["attempts"].append(run["id"])
                runs.append(run)
            if runs:
                batch["run_ids"] = [case["run_id"] for case in batch["cases"]]
                self._save_runs_and_batch(runs, batch, update=True)
            return self.batch(batch["id"])

    def archive(self, plan_id):
        with self.lock, self.manager.proc_lock:
            self._load(plan_id)
            with self.store.lock:
                rows = self.store.db.execute("SELECT id,status FROM runs WHERE json_extract(payload,'$.evaluation_plan_id')=?", (plan_id,)).fetchall()
            if any(row["status"] not in TERMINAL or row["id"] in self.manager.executing or
                   row["id"] in self.manager.processes or row["id"] in self.manager.policy_processes for row in rows):
                raise HTTPException(409, "计划仍有活动运行或进程清理，不能归档")
            with self.store.lock, self.store.db:
                self.store.db.execute("INSERT INTO resource_evaluation_archives VALUES(?,?) ON CONFLICT DO NOTHING", (plan_id, now()))
            self.bindings.release("plan", plan_id)
            return self.get_plan(plan_id)

    def prepare_run(self, run_id):
        run = self.store.get(run_id, private=True)
        plan = self._load(run["evaluation_plan_id"])
        with self.manager.proc_lock:
            lease = self.manager.execution_leases.get(run_id)
        self._verify_plan(plan, lease=lease)
        self.bindings._verify_pin("resource_evaluation_run", run_id, run["execution_binding"]["resource_binding"])

    def execute_cluster(self, run_id):
        from .cluster import execute_resource
        return execute_resource(self, run_id)

    def execute_environment(self, run_id, policy_config):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued" or not policy_config:
            return
        binding = run["execution_binding"]
        if binding["resource_evaluation_code_sha256"] != implementation_identity():
            raise RuntimeError("排队期间固定实例评估代码身份变化")
        directory = self.manager.directory / "runs" / run_id
        directory.mkdir(parents=True, exist_ok=True)
        atomic_json(directory / "spec.json", {key: run[key] for key in ("source_kind", "resource_case_id", "model_id", "max_steps", "seed", "max_wall_seconds")})
        with self.bindings.leases.prepare(binding["resource_binding"], run_id) as lease:
            request = {"schema_version": "composed-model-evaluation-request.v1", "resource_binding": binding["resource_binding"],
                "resource_inputs_root": lease["directory"], "policy_config": bounded_json(policy_config, 2 * 1024**2),
                "frozen_contract": binding["frozen_contract"], "output_dir": str(directory), "max_wall_seconds": run["max_wall_seconds"]}
            path = directory / "request-private.json"
            atomic_private_json(path, request)  # Embeds the policy bearer token.
            env = allowed_environment(PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
                PYTHONUNBUFFERED="1", MUJOCO_GL="egl")
            with (directory / "worker.log").open("w") as log:
                with self.manager.proc_lock:
                    if self.store.get(run_id)["status"] != "queued" or self.manager.stop.is_set():
                        return
                    self.store.update(run_id, status="running", started_at=now())
                    env = self.manager.execution_environment(run_id, env)
                    process = SupervisedProcess([binding["python"], "-u", "-m", "local_platform.resource_evaluation.worker",
                        "--request", str(path), "--output-dir", str(directory)], cwd=ROOT, env=env, stdout=log,
                        receipt_path=directory / "resource-worker-cleanup.json",
                        started=lambda child: self.manager.processes.__setitem__(run_id, child),
                        stderr=subprocess.STDOUT, start_new_session=True,
                        pass_fds=tuple(dict.fromkeys((*lease["pass_fds"],
                            *getattr(self.manager, "execution_fds", lambda _id: ())(run_id)))))
                    self.manager.processes[run_id] = process
                try:
                    deadline = time.monotonic() + run["max_wall_seconds"] + 10
                    while process.poll() is None:
                        if self.manager.stop.is_set() or self.store.get(run_id)["status"] in TERMINAL:
                            return
                        if time.monotonic() > deadline:
                            raise RuntimeError("固定实例评估超过墙钟预算")
                        time.sleep(.1)
                    process.wait(timeout=10)
                    if self.store.get(run_id)["status"] in TERMINAL:
                        return
                    result = bounded_json(directory / "result.json", 2 * 1024**2)
                    if binding["resource_evaluation_code_sha256"] != implementation_identity():
                        raise RuntimeError("执行期间固定实例评估代码身份变化")
                    result = self.validate_result(result, run, directory)
                    failed = result.get("execution_status") != "completed"
                    if process.returncode and not failed:
                        raise RuntimeError("评估执行器异常退出，不能采信完成结果")
                    getattr(self.manager, "execution_fds", lambda _id: ())(run_id)
                    self.store.update(run_id, status="failed" if failed else "succeeded", finished_at=now(), progress=1,
                        completed_episodes=0 if failed else 1, result=result,
                        error=json.dumps(result["episodes"][0].get("error"), ensure_ascii=False) if failed else None)
                    self.store.log(run_id, "固定实例评估完成：" + result["episodes"][0]["outcome"])
                finally:
                    self.manager.terminate(process)
                    with self.manager.proc_lock:
                        self.manager.processes.pop(run_id, None)

    @staticmethod
    def validate_result(result, run, directory, *, file_for=None):
        paths = {}
        binding = run["execution_binding"]
        resource = binding["resource_binding"]
        item = resource["instances"][0]
        if (result.get("schema_version") != "composed-model-evaluation-result.v1" or
                result.get("runtime_identity") != resource["evaluation_runtime_identity"] or
                result.get("contract_sha256") != binding["frozen_contract"]["sha256"] or
                result.get("execution_status") not in {"completed", "failed"}):
            raise RuntimeError("评估结果运行身份或冻结合同不一致")
        episodes = result.get("episodes")
        if not isinstance(episodes, list) or len(episodes) != 1:
            raise RuntimeError("评估结果必须覆盖一个固定实例")
        episode = episodes[0]
        steps = episode.get("control_steps")
        if (type(episode.get("success")) is not bool or type(steps) is not int or not 0 <= steps <= run["max_steps"] or
                episode.get("initial_snapshot_sha256") != item["snapshot"]["sha256"] or
                episode.get("case_id") != item["instance"]["version_id"] or
                episode.get("instance_version_id") != item["instance"]["version_id"] or
                episode.get("seed") != item["instance"]["data"]["seed"] or episode.get("policy_seed") != run["seed"]):
            raise RuntimeError("评估case、快照、步数或成功值与计划不一致")
        provenance = result.get("provenance", {})
        expected = {key: binding["policy"][key] for key in ("model_id", "model_manifest_sha256", "weights_sha256")}
        expected.update(policy_epoch=run["_policy_epoch"], resource_binding_identity_sha256=resource["identity_sha256"])
        if any(provenance.get(key) != value for key, value in expected.items()):
            raise RuntimeError("评估结果丢失模型、策略epoch或固定资源身份")
        trace = episode.get("trace")
        if not isinstance(trace, dict) or trace.get("rows") != steps:
            raise RuntimeError("动作证据与实际控制步数不一致")
        artifacts = [trace, *ResourceEvaluationService._image_entries(episode.get("images", {}))]
        for artifact in artifacts:
            name = artifact.get("path")
            if not isinstance(name, str) or Path(name).name != name or name.startswith("."):
                raise RuntimeError("评估产物路径不是私有目录内的普通文件")
            maximum = 16 * 1024**2 if artifact is trace else 2 * 1024**2
            path = file_for(name, maximum) if file_for is not None else directory / name
            paths[name] = path
            if path.is_symlink() or not path.is_file() or path.stat().st_size != artifact.get("size_bytes"):
                raise RuntimeError("评估产物缺失或长度变化")
            if path.stat().st_size > maximum:
                raise RuntimeError("评估产物超出有界大小")
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if checksum != artifact.get("sha256"):
                raise RuntimeError("评估产物摘要变化")
        timing = binding["frozen_contract"]["timing"]
        last, previous_chunk, success_streak = None, None, 0
        predicate_keys = {"near_goal", "displaced_toward_goal", "height_preserved", "low_velocity", "physically_supported", "robot_contact_observed"}
        with paths[trace["path"]].open(encoding="utf-8") as stream:
            for index, line in enumerate(stream, 1):
                row = json.loads(line)
                if (index > steps or row.get("step") != index or row.get("inference_seq") != index or
                        row.get("prediction_horizon") != timing["prediction_horizon"] or
                        row.get("execution_horizon") != timing["execution_horizon"] or
                        row.get("chunk_offset") != (index - 1) % timing["execution_horizon"] or
                        not isinstance(row.get("chunk_id"), str) or not row["chunk_id"] or
                        not re.fullmatch(r"[0-9a-f]{64}", row.get("observation_payload_sha256", ""))):
                    raise RuntimeError("动作记录序号、模型分块或观测身份不一致")
                if previous_chunk is not None and ((row["chunk_offset"] > 0) != (row["chunk_id"] == previous_chunk)):
                    raise RuntimeError("动作记录分块连续性无效")
                previous_chunk = row["chunk_id"]
                raw, applied = row.get("raw_action"), row.get("applied", {})
                targets = applied.get("joint_position_targets_rad")
                if (not isinstance(raw, list) or len(raw) != 7 or
                        any(type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 1 for x in raw) or
                        not isinstance(targets, list) or len(targets) != 7 or
                        any(type(x) not in (int, float) or not math.isfinite(x) for x in targets) or
                        applied.get("auxiliary_controls") != binding["frozen_contract"]["action"]["gripper_mask"]["required"] or
                        applied.get("gripper_masked_source_value") != raw[6]):
                    raise RuntimeError("动作记录缺少真实原始动作、执行关节目标或夹爪屏蔽证据")
                expected_steps = index * item["task"]["data"]["initialization"]["parameters"]["control_substeps"]
                elapsed = row.get("simulation_time_seconds")
                if (row.get("physics_steps") != expected_steps or type(elapsed) not in (int, float) or
                        not math.isfinite(elapsed) or not math.isclose(elapsed, index * timing["native_control_period_seconds"], abs_tol=1e-7, rel_tol=1e-8) or
                        row.get("real_forward_for_this_action") is not (row["chunk_offset"] == 0)):
                    raise RuntimeError("动作记录的物理时序或真实前向标记不一致")
                predicate = row.get("predicate", {})
                checks = predicate.get("checks", {})
                if set(checks) != predicate_keys or any(type(value) is not bool for value in checks.values()):
                    raise RuntimeError("动作记录缺少完整的物理任务判据")
                success_streak = success_streak + 1 if all(checks.values()) else 0
                if (predicate.get("required_consecutive_success_steps") != 5 or
                        predicate.get("consecutive_success_steps") != success_streak or
                        row.get("success") is not (success_streak >= 5)):
                    raise RuntimeError("动作记录的连续成功计数不受实际控制步支持")
                last = row
        if (last is None and steps != 0) or (last is not None and last["step"] != steps):
            raise RuntimeError("动作记录行数与实际步数不一致")
        termination = episode.get("termination")
        completed = result["execution_status"] == "completed"
        if completed and (steps < 1 or termination not in {"success", "time_limit", "task_failure"}):
            raise RuntimeError("完成评估没有有效物理终止原因")
        if completed and episode["success"] != (termination == "success"):
            raise RuntimeError("评估成功值与物理终止原因矛盾")
        if not completed and (episode["success"] or termination not in {"policy_error", "environment_error", "wall_time_budget"}):
            raise RuntimeError("失败评估的错误状态无效")
        if completed and (episode.get("snapshot_restored_exactly") is not True or
                (termination == "time_limit" and steps != run["max_steps"]) or
                last.get("success") != episode["success"] or last.get("predicate") != episode.get("predicate")):
            raise RuntimeError("完成结果缺少完整恢复、终止时刻或任务判据证据")
        if completed and binding["frozen_contract"]["capture"] and set(episode.get("images", {})) != {
                "before_overview", "before_wrist", "after_overview", "after_wrist"}:
            raise RuntimeError("完成结果缺少冻结双相机首尾图像")
        if episode["success"]:
            predicate = episode.get("predicate", {})
            checks = predicate.get("checks", {})
            if (set(checks) != predicate_keys or any(value is not True for value in checks.values()) or success_streak < 5):
                raise RuntimeError("成功结果缺少冻结物理任务判据")
        display = result.get("resource_evaluation", {})
        expected_display = {"success": episode["success"], "termination": termination, "control_steps": steps,
            "official_benchmark_score": False, "transfer_profile": binding["frozen_contract"], "provenance": provenance,
            "instance_version_id": item["instance"]["version_id"], "snapshot_sha256": item["snapshot"]["sha256"],
            "seed": item["instance"]["data"]["seed"], "policy_seed": run["seed"], "predicate": episode.get("predicate"),
            "outcome": "SUCCESS" if episode["success"] else "TASK_FAILURE" if completed else "EXECUTION_ERROR"}
        if (result.get("success") is not episode["success"] or result.get("official_benchmark_score") is not False or
                any(display.get(key) != value for key, value in expected_display.items())):
            raise RuntimeError("界面结果摘要与冻结合同、模型身份或原生结果不一致")
        summary = result.get("summary", {})
        if any(summary.get(key) != value for key, value in {"episodes": 1, "successes": int(episode["success"]),
                "control_steps": steps, "execution_status": result["execution_status"]}.items()):
            raise RuntimeError("原生结果摘要与回合证据不一致")
        image_fields = {"before_overview": "before_png_base64", "before_wrist": "before_wrist_png_base64",
                        "after_overview": "after_png_base64", "after_wrist": "after_wrist_png_base64"}
        images = episode.get("images", {})
        renders = display.get("renders", {})
        if not set(images) <= set(image_fields) or set(renders) != {image_fields[key] for key in images}:
            raise RuntimeError("界面图像集合与实际产物不一致")
        for key, image in images.items():
            if renders[image_fields[key]] != base64.b64encode(paths[image["path"]].read_bytes()).decode("ascii"):
                raise RuntimeError("界面图像与已校验的原生PNG字节不一致")
        episode.update(episode=1, steps=steps, reward=0., reward_available=False,
            outcome="SUCCESS" if completed and episode["success"] else "TASK_FAILURE" if completed else
                    "POLICY_ERROR" if termination == "policy_error" else "ENVIRONMENT_ERROR",
            terminated=termination == "success", truncated=termination == "time_limit")
        result.update(validation_kind="model_evaluation", trajectory=[], success=episode["success"])
        result["summary"] = {"episodes": 1, "completed_episodes": int(completed), "mean_reward": 0., "reward_available": False,
            "mean_steps": steps, "total_steps": steps, "success_rate": float(episode["success"]) if completed else None}
        provenance.update(benchmark="custom", task=run["task_id"], backend="mujoco", policy="registered_model",
            seed=run["seed"], python=binding["python_version"], executable=binding["python"], versions=binding["versions"],
            is_mock=False, eligible_for_comparison=False, official_benchmark_score=False, comparison_scope="custom_fixed_instance",
            protocol_sha256=binding["policy"]["protocol_sha256"], evaluation_protocol=binding["policy"]["protocol"])
        json.dumps(result, allow_nan=False)
        return result

    @staticmethod
    def _image_entries(value):
        if isinstance(value, dict):
            if "path" in value:
                return [value]
            return [entry for child in value.values() for entry in ResourceEvaluationService._image_entries(child)]
        if isinstance(value, list):
            return [entry for child in value for entry in ResourceEvaluationService._image_entries(child)]
        return []

    def release_run(self, run_id):
        self.bindings.release("run", run_id)
