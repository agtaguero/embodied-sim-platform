"""Persistent model evaluation plans, compatibility, and atomic runnable batches.

Missing assets exclude members explicitly before a plan is frozen. They never
silently disappear from a submitted batch or from the requested coverage count.
"""
from __future__ import annotations

import copy
import json
import uuid
from typing import Literal

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .model_control import digest


class EvaluationPlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str = Field(min_length=1, max_length=100)
    benchmark_id: str = Field(min_length=1, max_length=100)
    suite: str | None = Field(default=None, max_length=100)
    task_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    episodes: int = Field(default=1, ge=1, le=50)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_steps: int | None = Field(default=None, ge=1, le=20000)
    init_state_index: int = Field(default=0, ge=0, le=49)
    capture_mode: Literal["none", "preview", "video"] = "video"
    max_wall_seconds: int = Field(default=7200, ge=10, le=7200)
    robot_id: str | None = Field(default=None, max_length=100)
    control_mode: str | None = Field(default=None, max_length=100)
    observation_mode: str | None = Field(default=None, max_length=100)
    simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cpu"
    robotwin_task_config: Literal["clean", "randomized"] = "clean"
    dataset_split: Literal["pretrain", "target"] = "target"
    simpler_preset: str | None = Field(default=None, max_length=240)
    controlled_arm: Literal["left", "right"] = "right"


def _check_key(key):
    if key is not None and not 1 <= len(key) <= 128:
        raise HTTPException(422, "幂等键长度应为 1–128")


def _public_plan(value):
    return {key: item for key, item in value.items() if not key.startswith("_")}


_UNCHECKED = object()


def runtime_admission_reason(benchmark, options):
    """Read the same runtime prerequisites used when submitting a model run."""
    backend = next(iter(benchmark.get("backends", [])), {})
    if not backend.get("available", False):
        return backend.get("reason") or "Benchmark 运行时尚未就绪"
    if benchmark["id"] == "maniskill":
        capabilities = backend.get("capabilities", {})
        if options.get("simulation_backend") == "physx_cuda" and capabilities.get("gpu_physics_available") is False:
            return "ManiSkill CUDA 物理依赖尚未就绪，请运行 scripts/setup/setup_maniskill.sh --cuda"
        if capabilities.get("render_device_available") is False:
            return "ManiSkill 当前无法使用 SAPIEN GPU 渲染设备"
    if benchmark["id"] == "robocasa":
        from .benchmark_rpc import freeze_rpc_overlay
        try:
            freeze_rpc_overlay(benchmark["id"], backend.get("python_version"))
        except (OSError, ValueError) as exc:
            return str(exc)
    return None


def update_readiness(item, readiness, reasons):
    reasons = list(dict.fromkeys(reasons))
    runnable = item["level"] != "INCOMPATIBLE" and readiness in {"READY", "NEEDS_PROBE"}
    binding = dict(item["binding"], readiness=readiness, reasons=reasons, runnable=runnable)
    binding["sha256"] = digest({key: value for key, value in binding.items() if key != "sha256"})
    item.update(readiness=readiness, reasons=reasons, runnable=runnable, binding=binding)
    return item


def compatibility_item(model, benchmark, task, options, *, runtime_reason=_UNCHECKED):
    from .integration import resolve_binding
    options = dict(options)
    if benchmark["id"] == "maniskill":
        if options.get("observation_mode") not in {None, "state_dict"}:
            raise ValueError("模型适配使用 state_dict 与原生 RGB 渲染相机")
        options["observation_mode"] = "state_dict"
    native_task = dict(task, benchmark_id=benchmark["id"])
    binding = resolve_binding(model, native_task, options)
    level = binding.get("level", binding.get("compatibility", "INCOMPATIBLE"))
    readiness = binding.get("readiness", "NEEDS_PROBE")
    reasons = list(binding.get("reasons", []))
    if runtime_reason is _UNCHECKED:
        runtime_reason = runtime_admission_reason(benchmark, options)
    if runtime_reason:
        readiness = "MISSING_RUNTIME"
        reasons.append(runtime_reason)
    elif task.get("available") is False:
        readiness = "MISSING_ASSETS"
        reasons.append(task.get("reason") or "任务资产尚未就绪")
    if benchmark["id"] == "robotwin":
        asset_state = task.get("task_config_availability", {}).get(options.get("robotwin_task_config", "clean"), {})
        if asset_state.get("available") is False:
            readiness = "MISSING_ASSETS"
            reasons.append(asset_state.get("reason") or "所选 RoboTwin 配置缺少资产")
    if model.get("status") != "READY":
        readiness = "ADAPTER_PENDING"
        reasons.append("模型尚未注册验证成功")
    item = {"task_id": task["id"], "name": task.get("name", task["id"]), "suite": task.get("suite"),
            "benchmark_id": benchmark["id"], "level": level, "readiness": readiness,
            "runnable": level != "INCOMPATIBLE" and readiness in {"READY", "NEEDS_PROBE"},
            "reasons": list(dict.fromkeys(reasons)), "notes": list(binding.get("notes", [])),
            "binding": binding}
    return update_readiness(item, readiness, reasons)


def install_routes(app, manager):
    from .server import RunCreate, WORKER_SCRIPT, encode, now
    store = manager.store
    with store.lock, store.db:
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS evaluation_plans (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL,
                idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evaluation_batches (
                id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                payload TEXT NOT NULL, idempotency_key TEXT UNIQUE,
                FOREIGN KEY(plan_id) REFERENCES evaluation_plans(id)
            );
        """)

    def load_plan(identifier):
        with store.lock:
            row = store.db.execute("SELECT payload FROM evaluation_plans WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "模型评测计划不存在")
        value = json.loads(row[0])
        if value.get("plan_sha256") != digest({k: v for k, v in value.items() if k != "plan_sha256"}):
            raise HTTPException(409, "冻结评测计划内容已改变")
        return value

    def get_benchmark(identifier, refresh=False, *, display=False):
        inspect = manager.inspect_display if display else manager.inspect
        item = next((item for item in inspect(refresh=refresh)[0] if item["id"] == identifier), None)
        if item is None:
            raise HTTPException(422, "未知 Benchmark")
        return item

    @app.get("/api/algorithms")
    def algorithms():
        from .vla.catalog import MODELS
        return {"items": [{"id": key, "name": definition["name"], "adapter": definition["module"],
                           "runtime_id": definition["runtime"], "model_kind": "vision_language_action"}
                          for key, definition in MODELS.items()]}

    @app.get("/api/models/{model_id}/compatibility")
    def compatibility(model_id: str, benchmark_id: str, controlled_arm: Literal["left", "right"] = "right",
                      robotwin_task_config: Literal["clean", "randomized"] = "clean",
                      robot_id: str | None = None, control_mode: str | None = None,
                      dataset_split: Literal["pretrain", "target"] = "target",
                      simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cpu", refresh: bool = False):
        model = manager.models.model(model_id)
        benchmark = get_benchmark(benchmark_id, refresh=refresh, display=True)
        options = {"controlled_arm": controlled_arm, "robotwin_task_config": robotwin_task_config,
                   "robot_id": robot_id, "control_mode": control_mode,
                   "dataset_split": dataset_split, "simulation_backend": simulation_backend}
        try:
            runtime_reason = runtime_admission_reason(benchmark, options)
            items = [compatibility_item(model, benchmark, task, options, runtime_reason=runtime_reason) for task in benchmark["tasks"]]
            inspection = benchmark.get("runtime_inspection")
            if inspection and not inspection["checked_at"]:
                for item in items:
                    if item["level"] != "INCOMPATIBLE":
                        update_readiness(item, "NEEDS_PROBE", ["运行环境尚未检查，请点击检查运行环境"])
                        # NEEDS_PROBE may be runnable for a known native adapter.
                        # A cold display has no runtime evidence at all.
                        item["runnable"] = item["binding"]["runnable"] = False
                        item["binding"]["sha256"] = digest({key: value for key, value in item["binding"].items() if key != "sha256"})
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc
        if any(item["runnable"] for item in items):
            try:
                manager.models.evaluation_binding(model_id)
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                for item in items:
                    if item["runnable"]:
                        update_readiness(item, "MISSING_RUNTIME", [*item["reasons"], str(exc.detail)])
        return {"model_id": model_id, "benchmark_id": benchmark_id, "items": items,
                "runnable_tasks": sum(item["runnable"] for item in items), "requested_tasks": len(items)}

    @app.post("/api/evaluation-plans", status_code=201)
    def create_plan(spec: EvaluationPlanCreate, idempotency_key: str | None = Header(default=None)):
        from .integration import make_evaluation_protocol, verify_binding
        _check_key(idempotency_key)
        request = spec.model_dump()
        request_sha = digest(request)
        if idempotency_key:
            with store.lock:
                old = store.db.execute("SELECT id,request_sha256 FROM evaluation_plans WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if old:
                if old["request_sha256"] != request_sha:
                    raise HTTPException(409, "同一幂等键不能创建不同评测计划")
                return _public_plan(load_plan(old["id"]))
        model = manager.models.model(spec.model_id)
        if model.get("status") != "READY" or model.get("model_kind") not in {"vision_language_action", "external_policy_v2"}:
            raise HTTPException(409, "请选择通过观测动作准入的固定模型版本")
        if spec.seed + spec.episodes - 1 > 2**31 - 1:
            raise HTTPException(422, "回合种子超出范围")
        if spec.benchmark_id == "libero" and spec.init_state_index + spec.episodes > 50:
            raise HTTPException(422, "LIBERO 初态编号与回合数之和不能超过 50")
        benchmark = get_benchmark(spec.benchmark_id, refresh=True)
        tasks = [task for task in benchmark["tasks"] if spec.suite is None or task.get("suite", "default") == spec.suite]
        if spec.task_ids is not None:
            if len(spec.task_ids) != len(set(spec.task_ids)):
                raise HTTPException(422, "任务列表不能重复")
            if set(spec.task_ids) - {task["id"] for task in tasks}:
                raise HTTPException(422, "任务不属于所选 Benchmark 或套件")
            tasks = [task for task in tasks if task["id"] in spec.task_ids]
        if not tasks:
            raise HTTPException(422, "没有符合条件的任务")
        options = spec.model_dump(exclude_none=True)
        runtime_reason = runtime_admission_reason(benchmark, options)
        items, members = [], []
        fixed_model = None
        for task in tasks:
            try:
                item = compatibility_item(model, benchmark, task, options, runtime_reason=runtime_reason)
            except (ValueError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
            items.append(item)
            if not item["runnable"]:
                continue
            # Validate the model's frozen installation/runtime once per plan,
            # independent of the number of environment tasks in the suite.
            if fixed_model is None:
                fixed_model = manager.models.evaluation_binding(spec.model_id)
            integration = item["binding"]
            try:
                verify_binding(integration)
                protocol = make_evaluation_protocol(model, dict(task, benchmark_id=spec.benchmark_id), options, binding=integration)
            except (ValueError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
            policy = dict(copy.deepcopy(fixed_model), protocol=protocol, protocol_sha256=digest(protocol), integration_plan=integration)
            fields = {key: request[key] for key in ("capture_mode", "max_wall_seconds", "simulation_backend", "robotwin_task_config", "dataset_split", "simpler_preset")}
            fields.update({key: protocol[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")})
            fields.update(model_id=spec.model_id, purpose="model_evaluation", policy_id="registered_model",
                          init_state_index=protocol.get("init_state_index", spec.init_state_index))
            if spec.benchmark_id == "maniskill":
                for key in ("robot_id", "control_mode", "observation_mode"):
                    value = integration.get(key) or integration.get("target", {}).get(key) or request.get(key)
                    if value:
                        fields[key] = value
                # The adapter reads native state plus an actual render camera;
                # ManiSkill sensor RGB tensors would unnecessarily require CUDA torch.
                if request.get("observation_mode") not in {None, "state_dict"}:
                    raise HTTPException(422, "模型适配使用 state_dict 与原生 RGB 渲染相机")
                fields["observation_mode"] = "state_dict"
            run_spec = RunCreate(**fields)
            try:
                execution = manager.prepare(run_spec, policy_binding=policy)
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                update_readiness(item, "MISSING_RUNTIME", [*item["reasons"], str(exc.detail)])
                continue
            members.append({"spec": run_spec.model_dump(), "execution_binding": execution})
        value = {"id": uuid.uuid4().hex[:16], "created_at": now(), "model_id": spec.model_id,
                 "benchmark_id": spec.benchmark_id, "suite": spec.suite, "request": request,
                 "status": "READY" if members else "BLOCKED", "items": items,
                 "excluded": [item for item in items if not item["runnable"]], "requested_tasks": len(tasks),
                 "runnable_tasks": len(members), "planned_episodes": len(members) * spec.episodes,
                 "_members": members}
        value["plan_sha256"] = digest(value)
        with store.lock, store.db:
            if idempotency_key:
                old = store.db.execute("SELECT id,request_sha256 FROM evaluation_plans WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if old:
                    if old["request_sha256"] != request_sha:
                        raise HTTPException(409, "同一幂等键不能创建不同评测计划")
                    return _public_plan(load_plan(old["id"]))
            store.db.execute("INSERT INTO evaluation_plans VALUES(?,?,?,?,?)", (value["id"], value["created_at"], encode(value), idempotency_key, request_sha))
        return _public_plan(value)

    @app.get("/api/evaluation-plans/{plan_id}")
    def get_plan(plan_id: str):
        value = load_plan(plan_id)
        if value.get("source_kind") == "qualified_composed_instances":
            return manager.resource_evaluation.get_plan(plan_id)
        return _public_plan(value)

    def snapshot(identifier):
        with store.lock:
            row = store.db.execute("SELECT payload FROM evaluation_batches WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise HTTPException(404, "模型评测批次不存在")
            value = json.loads(row[0])
            if value.get("source_kind") == "qualified_composed_instances":
                return manager.resource_evaluation.batch(identifier)
            rows = store.db.execute("""
                SELECT json_remove(r.payload, '$.result', '$.execution_binding') AS run,
                       CASE WHEN r.status='succeeded' THEN json_extract(r.payload, '$.result.episodes') END AS episodes
                FROM json_each(?) selected JOIN runs r ON r.id=selected.value ORDER BY selected.key
            """, (json.dumps(value["run_ids"]),)).fetchall()
        deleted = value.get("deleted_tasks", 0)
        if len(rows) != len(value["run_ids"]) or len(rows) + deleted != value["planned_tasks"]:
            raise HTTPException(409, "批次运行记录不完整")
        runs = [store.public(json.loads(row["run"])) for row in rows]
        counts = {status: sum(run["status"] == status for run in runs) for status in ("queued", "running", "succeeded", "failed", "cancelled")}
        complete = sum(counts[key] for key in ("succeeded", "failed", "cancelled")) == len(runs)
        status = ("failed" if deleted else "cancelled" if counts["cancelled"] else "failed" if counts["failed"] else "succeeded") if complete else (
            "running" if any(counts[key] for key in ("running", "succeeded", "failed", "cancelled")) else "queued")
        episodes = [episode for row in rows for episode in json.loads(row["episodes"] or "[]")]
        covered = counts["succeeded"] == value["planned_tasks"]
        score = (sum(e["success"] for e in episodes) / len(episodes)
                 if covered and episodes and all(type(e.get("success")) is bool for e in episodes) else None)
        return dict(value, status=status, runs=runs, completed_tasks=counts["succeeded"], failed_tasks=counts["failed"],
                    cancelled_tasks=counts["cancelled"], running_tasks=counts["running"], queued_tasks=counts["queued"],
                    deleted_tasks=deleted, results_complete=not deleted,
                    finished_tasks=sum(counts[key] for key in ("succeeded", "failed", "cancelled")) + deleted,
                    coverage=counts["succeeded"] / value["planned_tasks"], requested_coverage=counts["succeeded"] / value["requested_tasks"],
                    completed_episodes=len(episodes), success_rate=score,
                    validation_kind="model_evaluation", comparison_scope="experimental_transfer",
                    eligible_for_comparison=covered, full_requested_scope=covered and value["planned_tasks"] == value["requested_tasks"])

    @app.post("/api/evaluation-plans/{plan_id}/runs", status_code=202)
    def execute_plan(plan_id: str, idempotency_key: str | None = Header(default=None)):
        _check_key(idempotency_key)
        with store.lock:
            if idempotency_key:
                previous = store.db.execute("SELECT id,plan_id FROM evaluation_batches WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if previous and previous["plan_id"] != plan_id:
                    raise HTTPException(409, "同一幂等键不能执行不同评测计划")
            previous = store.db.execute("SELECT id FROM evaluation_batches WHERE plan_id=?", (plan_id,)).fetchone()
            if previous:
                return snapshot(previous["id"])
        plan = load_plan(plan_id)
        if plan.get("source_kind") == "qualified_composed_instances":
            return manager.resource_evaluation.execute_plan(plan_id, idempotency_key)
        if not plan["_members"]:
            raise HTTPException(409, "计划没有可执行任务；资产就绪后请重新创建计划")
        fresh = manager.models.evaluation_binding(plan["model_id"])
        for member in plan["_members"]:
            fixed = member["execution_binding"]["policy"]
            if any(fresh[key] != fixed[key] for key in ("model_id", "model_manifest_sha256", "weights_sha256", "runtime")):
                raise HTTPException(409, "模型身份已改变，请重新创建计划")
            current = manager.prepare(RunCreate(**member["spec"]), policy_binding=fixed)
            if current != member["execution_binding"]:
                raise HTTPException(409, "环境身份已改变，请重新创建计划")
        identifier, timestamp = uuid.uuid4().hex[:16], now()
        config = manager.config()
        runs = []
        for member in plan["_members"]:
            binding = member["execution_binding"]
            runs.append(dict(member["spec"], id=uuid.uuid4().hex[:16], evaluation_plan_id=plan_id,
                             evaluation_batch_id=identifier, status="queued", created_at=timestamp, started_at=None,
                             finished_at=None, completed_episodes=0, progress=0, error=None, result=None,
                             execution_binding=binding, _runtime_config=config, _policy_epoch=uuid.uuid4().hex,
                             _command_prefix=[binding["python"], "-u", str(WORKER_SCRIPT)], _expected_versions=dict(binding["versions"])))
        value = {"id": identifier, "plan_id": plan_id, "created_at": timestamp, "model_id": plan["model_id"],
                 "benchmark_id": plan["benchmark_id"], "suite": plan["suite"], "run_ids": [run["id"] for run in runs],
                 "requested_tasks": plan["requested_tasks"], "planned_tasks": len(runs),
                 "planned_episodes": plan["planned_episodes"], "excluded": plan["excluded"], "plan_sha256": plan["plan_sha256"]}
        payloads = [encode(run) for run in runs]
        with store.lock, store.db:
            if idempotency_key:
                previous = store.db.execute("SELECT id,plan_id FROM evaluation_batches WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if previous and previous["plan_id"] != plan_id:
                    raise HTTPException(409, "同一幂等键不能执行不同评测计划")
            previous = store.db.execute("SELECT id FROM evaluation_batches WHERE plan_id=?", (plan_id,)).fetchone()
            if previous:
                return snapshot(previous["id"])
            for run, payload in zip(runs, payloads):
                store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], "queued", timestamp, payload))
            store.db.execute("INSERT INTO evaluation_batches VALUES(?,?,?,?,?)", (identifier, plan_id, timestamp, encode(value), idempotency_key))
        for run in runs:
            store.log(run["id"], f"模型评测批次 {identifier} 已冻结；{len(runs)}/{plan['requested_tasks']} 项可执行，排除项保留在计划中。")
            manager.queue.put(run["id"])
        return snapshot(identifier)

    @app.get("/api/evaluation-batches")
    def batches():
        with store.lock:
            ids = [row[0] for row in store.db.execute("SELECT id FROM evaluation_batches ORDER BY created_at DESC LIMIT 30").fetchall()]
        return {"items": [snapshot(identifier) for identifier in ids]}

    @app.get("/api/evaluation-batches/{batch_id}")
    def batch(batch_id: str):
        return snapshot(batch_id)

    @app.post("/api/evaluation-batches/{batch_id}/cancel")
    def cancel(batch_id: str):
        for run_id in snapshot(batch_id)["run_ids"]:
            try:
                manager.cancel(run_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
        return snapshot(batch_id)
