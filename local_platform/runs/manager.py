"""Own run dispatch, native children and bounded runtime inspection."""
from __future__ import annotations

from local_platform.persistence.business_queue import notify_submission
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from fastapi import HTTPException
from local_platform import runtimes
from local_platform.installation_paths import runtime_settings_paths
from local_platform.worker_resources import DispatchPool, reap_process
from local_platform.benchmarks.catalog import RETIRED_BENCHMARKS, manifest_digest
from local_platform.runs.media_api import read_manifest
from local_platform.models.control import ModelControl
from local_platform.native.serde import atomic_private_json, bounded_json
from .bindings import freeze_execution_binding, integration_runner_identity, verify_execution_binding
from .codec import encode, now
from .constants import ROOT, TERMINAL
from .models import RunCreate
from .repository import Store
from .results import validate_worker_result
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess

RESOURCE_SOURCE = "qualified_composed_instances"
PROTOCOL_SOURCE = "protocol_cases"
NATIVE_SOURCES = frozenset({"robodojo_native", "maniskill_native", "simpler_native", "robotwin_serial_native", "robocasa_serial_native", "libero_native"})


class Manager:
    def __init__(self, directory: Path, *, cluster_execution=None, capacity=None):
        # Native log/video/media readers compare canonical absolute paths. Make a
        # relative data root absolute lexically, without following symlinks.
        directory = Path(os.path.abspath(directory))
        self.store = Store(directory)
        self.directory = directory
        self.queue: queue.Queue[str | None] = queue.Queue()
        self.stop = threading.Event()
        self.proc_lock = threading.RLock()
        self.processes: dict[str, subprocess.Popen] = {}
        self.policy_processes: dict[str, subprocess.Popen] = {}
        self.executing: set[str] = set()
        self.cache_lock = threading.RLock()
        self.inspection_lock = threading.Lock()
        self.display_lock = threading.Lock()
        self.cached: tuple[float, list, dict] | None = None
        self.cached_config: str | None = None
        self.display_cached: tuple[str, list, dict] | None = None
        self.inspection_checked_at: str | None = None
        self.inspection_error: tuple[str, str] | None = None
        self.inspection_pending: str | None = None
        self.inspection_epoch = 0
        self.thread: threading.Thread | None = None
        self.threads = []
        self.dispatch_pool = None
        self._started = False
        from local_platform.execution_capacity import ExecutionCapacity
        self.cluster_execution = cluster_execution
        self.compute_lock = capacity if capacity is not None else ExecutionCapacity(directory, cluster_execution=cluster_execution)
        self.execution_leases = {}
        self._pending_execution_cleanup = {}
        self.models = ModelControl(directory, self.terminate, self.compute_lock)
        # Services owning each run source kind, declared once by the app factory.
        self.run_handlers = {}

    def register_run_handler(self, source_kind, service):
        if source_kind not in NATIVE_SOURCES | {RESOURCE_SOURCE, PROTOCOL_SOURCE}:
            raise ValueError("Unknown run source kind: " + str(source_kind))
        if source_kind in self.run_handlers:
            raise ValueError("Run source kind already has a handler: " + source_kind)
        if self._started:
            raise RuntimeError("Run handlers must be registered before the manager starts")
        self.run_handlers[source_kind] = service

    def config(self) -> dict:
        path = self.directory / "settings.json"
        return runtime_settings_paths(json.loads(path.read_text()), ROOT) if path.exists() else {"runtimes": {}}

    def inspect(self, refresh=False) -> tuple[list, dict]:
        # Strict admission keeps its existing 30-second freshness policy. The
        # long-running native probes never hold the presentation snapshot lock.
        with self.inspection_lock:
            config = self.config()
            key = json.dumps(config, sort_keys=True)
            with self.cache_lock:
                if self.config() != config:
                    raise HTTPException(409, "运行时设置已改变，请重新检查")
                if (not refresh and self.cached is not None and self.cached_config == key
                        and time.monotonic() - self.cached[0] <= 30):
                    return self.cached[1], self.cached[2]
                epoch = self.inspection_epoch
                self.inspection_pending = key
            try:
                if refresh:
                    runtimes.invalidate_probe_cache()
                cluster = getattr(self, "cluster_execution", None)
                if getattr(cluster, "environment_routes", None):
                    from .environment_display import inspect_routes
                    catalog, system = inspect_routes(cluster, self.stop.is_set)
                elif cluster is not None:
                    import uuid
                    from local_platform.cluster_execution.runner import RemoteWorkerRunner
                    inspected = RemoteWorkerRunner(cluster).run("runtime_inspection", "runtime-" + uuid.uuid4().hex,
                        "runtime.probe", {"config": {}}, route="runtime_inspection", cancelled=self.stop.is_set)
                    try:
                        catalog, system = inspected.result["catalog"], inspected.result["system"]
                        inspected.handle.cleanup_inputs()
                    finally:
                        inspected.close()
                else:
                    catalog = runtimes.get_catalog(config)
                    system = runtimes.probe_system(config)
                with self.cache_lock:
                    if epoch != self.inspection_epoch or self.config() != config:
                        raise HTTPException(409, "运行时设置已改变，请重新检查")
                    self.cached = time.monotonic(), catalog, system
                    self.cached_config = key
                    self.inspection_checked_at = now()
                    self.inspection_error = None
                    return catalog, system
            except Exception as exc:
                with self.cache_lock:
                    if epoch == self.inspection_epoch and self.config() == config:
                        self.inspection_error = key, str(getattr(exc, "detail", exc))[:1000]
                raise
            finally:
                with self.cache_lock:
                    if self.inspection_pending == key:
                        self.inspection_pending = None

    def inspect_display(self, refresh=False) -> tuple[list, dict]:
        """Read-only presentation: no TTL-driven native inspection.

        These copies never authorize execution. Cold/config-changed readers get
        a manifest catalog explicitly marked unchecked; strict callers retain
        inspect(), including its normal expiry and explicit cache invalidation.
        """
        config = self.config()
        key = json.dumps(config, sort_keys=True)
        cluster = getattr(self, "cluster_execution", None)
        probes = getattr(cluster, "display_probes", None)
        status_update, published = {}, None
        routes = getattr(cluster, "environment_routes", None)
        observations = {}
        if routes and probes is not None:
            from .environment_display import observe_routes
            observations = observe_routes(probes, routes, config, refresh)
        elif probes is not None:
            try:
                status_update, published = probes.observe(
                    "runtime_inspection", "runtime.probe", {"config": {}}, route="runtime_inspection",
                    fingerprint=config, start=refresh, refresh=refresh, max_age=30,
                )
            except ValueError as error:
                if refresh:
                    raise HTTPException(422, str(error)) from error
                status_update = {"error": str(error), "refreshing": False}
        elif refresh:
            self.inspect(refresh=True)
        with self.display_lock:
            with self.cache_lock:
                needs_cold = (self.cached is None or self.cached_config != key
                              or bool(routes and probes is not None))
                cold = self.display_cached
            if needs_cold and (cold is None or cold[0] != key):
                # Even package metadata can block on a broken interpreter.
                # Cold display uses only manifests, paths and local OS metadata.
                cold = key, runtimes.display_catalog(config), runtimes.display_system(config)
                with self.cache_lock:
                    if self.config() != config:
                        raise HTTPException(409, "运行时设置已改变，请重新读取")
                    self.display_cached = cold
            with self.cache_lock:
                if self.config() != config:
                    raise HTTPException(409, "运行时设置已改变，请重新读取")
                checked = self.cached is not None and self.cached_config == key
                snapshot = self.cached if checked and not (routes and probes is not None) else cold
                assert snapshot is not None
                catalog, system = deepcopy(snapshot[1:])
                error = self.inspection_error[1] if self.inspection_error and self.inspection_error[0] == key else None
                status = {"state": "error" if error else "checked" if checked else "unchecked",
                          "checked_at": self.inspection_checked_at if checked else None,
                          "stale": bool(checked and time.monotonic() - self.cached[0] > 30),
                          "refreshing": self.inspection_pending == key, "error": error}
                if routes:
                    from .environment_display import merge
                    if probes is not None or not checked:
                        return merge(routes, observations, catalog, system)
                    for item in catalog:
                        if item["id"] in routes:
                            item["runtime_inspection"].update(status)
                    system["runtime_inspection"] = status
                    return catalog, system
                if status_update:
                    if published is not None:
                        catalog, system = published["catalog"], published["system"]
                        status["checked_at"] = status_update["checked_at"]
                    status.update({k: v for k, v in status_update.items() if k != "checked_at"})
                    status["state"] = "error" if status["error"] else "checked" if status["checked_at"] else "unchecked"
                system["runtime_inspection"] = status
                for item in catalog:
                    item["runtime_inspection"] = deepcopy(status)
                return catalog, system

    def start(self):
        # Ownership must precede every restart recovery operation. Constructing
        # the module-level ASGI app alone must not take over a running service.
        if self._started:
            return
        self.compute_lock.start()
        self._started = True
        try:
            remote_recovery = []
            cluster = getattr(self, "cluster_execution", None)
            if cluster is None:
                self.store.recover()
            else:
                with self.store.lock:
                    rows = self.store.db.execute("SELECT id FROM runs WHERE status NOT IN ('succeeded','failed','cancelled')").fetchall()
                from local_platform.persistence.business_queue import for_capacity
                queue = for_capacity(self.compute_lock)
                attempts = cluster.executor.store.list()
                for row in rows:
                    run = self.store.get(row[0], private=True)
                    state = queue.restart_state("run", run["id"]) if queue else None
                    if state is not None:
                        if state in {"DISPATCHED", "ACTIVE"} and run["status"] == "running":
                            self.store.update(run["id"], status="queued", phase="reconciling_remote_attempt")
                        continue
                    scope = ("native" if run.get("source_kind") in NATIVE_SOURCES else
                             "qualified_composed_instances" if run.get("source_kind") == "qualified_composed_instances" else "generic_run")
                    remote = any(item["scope"] == scope and item["run_id"] == run["id"] for item in attempts)
                    if (run.get("source_kind") in NATIVE_SOURCES or run.get("source_kind") in
                            {None, "generic_run", "qualified_composed_instances"}) and remote:
                        self.store.update(run["id"], status="queued", phase="reconciling_remote_attempt")
                        remote_recovery.append(run["id"])
                    else:
                        self.store.update(run["id"], status="failed", finished_at=now(),
                                          error="控制服务重启；未确认远端attempt的运行不会自动重复执行")
            if self.run_handlers.get(PROTOCOL_SOURCE) is not None:
                from local_platform.protocol_execution.history_controllers import recover_controllers
                recover_controllers(self.run_handlers[PROTOCOL_SOURCE])
            self.models.start()
            from local_platform.native.resource_requirements import run_mode
            self.dispatch_pool = DispatchPool(self.queue, self._dispatch_run, self.compute_lock,
                                              self.stop, "local-scheduler", business_lane="run",
                                              resource_mode=lambda identifier: run_mode(self.store.get(identifier)),
                                              workload="execution").start()
            self.thread = self.dispatch_pool.thread
            self.threads = [self.thread]
            for run_id in remote_recovery:
                self.queue.put(run_id)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def terminate(process: subprocess.Popen):
        # The session leader may already have exited while native helpers remain.
        # We own the process group created by start_new_session, not just its leader.
        reap_process(process)

    def close(self, *, release_owner=True):
        if not self._started:
            return
        self.compute_lock.begin_shutdown()
        self.stop.set()
        self.models.close()
        with self.proc_lock:
            active = [(mapping, run_id, process) for mapping in (self.processes, self.policy_processes)
                      for run_id, process in mapping.items()]
        for mapping, run_id, process in active:
            self.store.update(run_id, status="failed", finished_at=now(), error="服务停止，运行中断")
            self.terminate(process)
            with self.proc_lock:
                if mapping.get(run_id) is process:
                    mapping.pop(run_id)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close(timeout=10)
        schedulers = self.threads or ([self.thread] if self.thread else [])
        for _ in schedulers:
            self.queue.put(None)
        for thread in schedulers:
            if thread.ident is not None:
                thread.join(timeout=10)
        threads = (*schedulers, self.models.pretrained.thread)
        if any(thread is not None and thread.is_alive() for thread in threads):
            raise RuntimeError("执行线程仍在收尾，控制面所有权保持占用")
        finish_external_cleanup = getattr(self.models, "finish_external_cleanup", None)
        if finish_external_cleanup:
            finish_external_cleanup()
        if self.run_handlers.get(RESOURCE_SOURCE) is not None:
            # Runtime probes can borrow a run's allocation and retain their
            # inherited descriptor after a failed reap. Stop them first.
            self.run_handlers[RESOURCE_SOURCE].close()
        for run_id, outcome in list(self._pending_execution_cleanup.items()):
            if self.store.get(run_id).get('source_kind') in NATIVE_SOURCES:
                self._release_native_execution(run_id, outcome)
            else:
                self._release_generic_execution(run_id, outcome)
        if self._pending_execution_cleanup or self.execution_leases:
            raise RuntimeError("执行资源仍在清理，控制面所有权保持占用")
        if release_owner:
            self.compute_lock.close()
            self._started = False

    def execution_fds(self, run_id):
        with self.proc_lock:
            lease = self.execution_leases.get(run_id)
        if lease is None:
            if self.thread is not None and self.thread.is_alive():
                raise RuntimeError("运行缺少有效的执行容量租约")
            return ()  # Standalone diagnostics which never start a scheduler.
        lease.assert_current()
        return lease.pass_fds

    def execution_environment(self, run_id, environment=None):
        with self.proc_lock:
            lease = self.execution_leases.get(run_id)
        return lease.child_environment(environment) if lease else (allowed_environment() if environment is None else dict(environment))

    def prepare(self, spec: RunCreate, *, policy_binding=None) -> dict:
        if getattr(self, "cluster_execution", None) is not None:
            if policy_binding is not None:
                raise HTTPException(409, "云端策略必须由目标镜像的新资格与预检生成，不能继承本机冻结策略")
            return self._prepare_cluster(spec)
        if spec.benchmark_id in RETIRED_BENCHMARKS:
            raise HTTPException(410, "此前期测试任务已移除，请选择 RoboCasa、LIBERO、RoboTwin、ManiSkill 或 SimplerEnv")
        catalog, _ = self.inspect()
        benchmark = next((b for b in catalog if b["id"] == spec.benchmark_id), None)
        if benchmark is None:
            raise HTTPException(422, "未知 benchmark")
        task = next((task for task in benchmark["tasks"] if task["id"] == spec.task_id), None)
        if task is None:
            raise HTTPException(422, "任务不属于所选 benchmark")
        if task.get("available") is False:
            raise HTTPException(409, task.get("reason") or "任务资产或运行配置尚未就绪")
        if spec.benchmark_id == "robotwin":
            state = task.get("task_config_availability", {}).get(spec.robotwin_task_config, {})
            if state.get("available") is False:
                raise HTTPException(409, state.get("reason") or "RoboTwin 所选场景配置的资产尚未就绪")
        if spec.seed + spec.episodes - 1 > 2**31 - 1:
            raise HTTPException(422, "递增的回合种子超出范围")
        robots = task.get("supported_robots", [])
        if spec.robot_id and robots and spec.robot_id not in robots:
            raise HTTPException(422, "此任务不支持所选机器人")
        backend = next((b for b in benchmark["backends"] if b["id"] == spec.backend_id), None)
        if backend is None:
            raise HTTPException(422, "该 benchmark 不支持所选物理后端")
        if not backend["available"]:
            raise HTTPException(409, backend.get("reason") or "该运行时尚未就绪")
        if spec.benchmark_id == "maniskill":
            capabilities = backend.get("capabilities", {})
            if spec.simulation_backend == "physx_cuda" and capabilities.get("gpu_physics_available") is False:
                raise HTTPException(409, "ManiSkill CUDA 物理依赖尚未就绪，请运行 scripts/setup/setup_maniskill.sh --cuda")
            observation = spec.observation_mode or task.get("default_observation_mode")
            modes = task.get("supported_observation_modes", [])
            texture_mode = "any_textures" in modes and observation in {"rgb", "rgbd", "rgb+segmentation"}
            if spec.observation_mode and (observation == "any_textures" or observation not in modes and not texture_mode):
                raise HTTPException(422, "此任务不支持所选观测模式")
            visual = observation not in {None, "state", "state_dict", "none"}
            if visual and capabilities.get("cuda_available") is False:
                raise HTTPException(409, "ManiSkill 视觉观测需要 CUDA PyTorch 与可访问的 GPU")
            needs_renderer = visual or task.get("requires_renderer") or spec.capture_mode != "none" or spec.purpose == "model_evaluation"
            if needs_renderer and capabilities.get("render_device_available") is False:
                raise HTTPException(409, "ManiSkill 当前无法使用 SAPIEN GPU 渲染设备")
        if spec.benchmark_id != "maniskill" and spec.simulation_backend != "physx_cpu":
            raise HTTPException(422, "此 benchmark 的原生物理后端固定，不接受 simulation_backend 覆盖")
        if spec.benchmark_id == "libero" and any((spec.robot_id, spec.control_mode, spec.observation_mode)):
            raise HTTPException(422, "LIBERO 使用原生固定机器人、控制器和观测约定")
        if spec.benchmark_id in {"robocasa", "robotwin"} and spec.observation_mode:
            raise HTTPException(422, "此 benchmark 使用原生观测格式")
        if spec.benchmark_id == "simpler" and spec.observation_mode not in {None, "rgbd"}:
            raise HTTPException(422, "SimplerEnv 使用原生 rgbd 观测")
        if spec.simpler_preset and (spec.benchmark_id != "simpler" or
                spec.simpler_preset not in {preset["id"] for preset in task.get("protocol_presets", [])}):
            raise HTTPException(422, "SimplerEnv 预设不属于所选原生任务")
        evaluation = spec.purpose == "model_evaluation"
        if evaluation:
            if not spec.model_id:
                raise HTTPException(422, "模型评测需要已注册模型")
            policy_binding = policy_binding or self.models.evaluation_binding(spec.model_id, spec.task_id, spec.init_state_index, spec.episodes)
            if policy_binding.get("model_id") != spec.model_id:
                raise HTTPException(422, "评测模型与冻结身份不一致")
            protocol = policy_binding["protocol"]
            expected = {key: protocol[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")}
            if "init_state_index" in protocol:
                expected["init_state_index"] = protocol["init_state_index"]
            if any(getattr(spec, key) != value for key, value in expected.items()) or spec.policy_id != "registered_model" or not spec.model_id:
                raise HTTPException(422, "模型评测必须使用固定案例、种子、时长与注册模型")
        elif spec.model_id is not None:
            raise HTTPException(422, "环境检查不接受模型身份")
        elif spec.policy_id not in {p["id"] for p in benchmark["policies"]}:
            raise HTTPException(422, "所选策略尚未注册")
        binding = freeze_execution_binding(spec.model_dump(), backend)
        if evaluation:
            binding["policy"] = policy_binding
            if policy_binding.get("integration_plan"):
                binding["integration_runner_sha256"] = integration_runner_identity()
                from local_platform.benchmarks.rpc import freeze_rpc_overlay
                try:
                    overlay = freeze_rpc_overlay(spec.benchmark_id, binding["python_version"])
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if overlay:
                    binding["rpc_overlay"] = overlay
                    binding["versions"].update(overlay["versions"])
        return binding

    def _prepare_cluster(self, spec):
        from local_platform.cluster_execution.artifacts import canonical
        from local_platform.cluster_execution.runner import RemoteWorkerRunner
        import uuid
        cluster = self.cluster_execution
        route = "generic_run"
        if spec.purpose == "model_evaluation" and spec.model_id:
            profile = cluster.profile_for_model(spec.model_id, self.models, "service.evaluation", "generic_run")
        else:
            try:
                from local_platform.cluster_execution.environment_routes import environment_profile
                route, profile = environment_profile(cluster, spec.benchmark_id)
            except ValueError as exc:
                target = f"generic_run.{spec.benchmark_id}" if getattr(cluster, "environment_routes", None) else "generic_run"
                raise HTTPException(503, f"本站尚未配置可用的通用运行镜像（{target}），运行未创建") from exc
        if spec.purpose == "model_evaluation" and spec.model_id and not str(spec.model_id).startswith("mv_"):
            from local_platform.vla.resources import require_model_vram
            require_model_vram(profile, self.models.model(spec.model_id))
        document = {"schema": "cluster-evaluation-preflight.v1", "spec": spec.model_dump(),
                    "cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256}}
        invocation, inputs = {"document": {"$input": "preflight.json"}}, {"preflight.json": canonical(document)}
        if spec.purpose == "model_evaluation":
            if not spec.model_id:
                raise HTTPException(422, "模型评测需要已注册模型")
            if spec.model_id.startswith("mv_"):
                inputs["external.json"] = canonical(cluster.external_models.projection(spec.model_id, profile))
                invocation["external_file"] = {"$input": "external.json"}
            else:
                proof = cluster.model_qualifications.binding(spec.model_id, profile)
                inputs["qualification.json"] = canonical(proof)
                invocation["qualification_file"] = {"$input": "qualification.json"}
        verified = RemoteWorkerRunner(cluster).run("evaluation_preflight", "epreflight-" + uuid.uuid4().hex,
            "service.evaluation_preflight", invocation, inputs=inputs, route=route, profile=profile, cancelled=self.stop.is_set)
        with verified:
            binding = verified.result["binding"]
            identity = verified.result["cluster"]
            if identity["profile_sha256"] != profile.sha256 or identity["image_digest"] != profile.image:
                raise ValueError("Generic preflight must use the actual evaluation image/profile")
            if route != "generic_run":
                identity = {**identity, "environment_route": route}
            verified.handle.cleanup_inputs()
            return {**binding, "cluster": {**identity, "preflight_attempt_id": verified.attempt["attempt_id"],
                                          "preflight_result_sha256": verified.attempt["result_sha256"]}}

    def _execute_cluster(self, run_id):
        from local_platform.cluster_execution.artifacts import canonical
        from local_platform.cluster_execution.models import AttemptFenced
        from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
        cluster = self.cluster_execution
        with self.proc_lock:
            run = self.store.get(run_id, private=True)
            if self.stop.is_set() or run['status'] not in {'queued', 'running'}:
                return
        binding = run.get("execution_binding", {})
        identity = binding.get("cluster", {})
        if run.get("purpose") == "model_evaluation" and run.get("model_id"):
            route = "generic_run"
            profile = cluster.profile_for_model(run["model_id"], self.models, "service.evaluation", route)
        else:
            from local_platform.cluster_execution.environment_routes import environment_profile
            route, profile = environment_profile(cluster, run.get("benchmark_id"))
        if (identity.get("image_digest") != profile.image or identity.get("profile_sha256") != profile.sha256
                or identity.get("environment_route", "generic_run") != route):
            raise RuntimeError("旧本机运行或已变化的云端镜像不能执行；请重新冻结运行")
        receipt = cluster.executor.store.get(identity["preflight_attempt_id"])
        if (receipt["state"] != "succeeded" or not receipt["cleanup_complete"]
                or receipt["result_sha256"] != identity["preflight_result_sha256"]):
            raise RuntimeError("云端运行预检证据不可用")
        runner = RemoteWorkerRunner(cluster)
        attempts = [row for row in cluster.executor.store.list() if row["scope"] == "generic_run" and row["run_id"] == run_id]
        if attempts:
            attempt = max(attempts, key=lambda row: row["fencing_token"])
            handle = RemoteHandle(runner, attempt)
        else:
            projected = {key: value for key, value in run.items()
                         if key not in {"_runtime_config", "_command_prefix", "_expected_versions"}}
            document = {"schema": "cluster-evaluation-invocation.v1", "cluster": identity, "run": projected}
            invocation, inputs = {"document": {"$input": "run.json"}}, {"run.json": canonical(document)}
            if run.get("purpose") == "model_evaluation":
                if run["model_id"].startswith("mv_"):
                    inputs["external.json"] = canonical(cluster.external_models.projection(run["model_id"], profile))
                    invocation["external_file"] = {"$input": "external.json"}
                else:
                    proof = cluster.model_qualifications.binding(run["model_id"], profile)
                    inputs["qualification.json"] = canonical(proof)
                    invocation["qualification_file"] = {"$input": "qualification.json"}
            handle = runner.begin("generic_run", run_id, "service.evaluation", invocation, inputs=inputs, route=route, profile=profile)
        with self.proc_lock:
            cancelled = self.stop.is_set() or self.store.get(run_id)['status'] not in {'queued', 'running'}
            if not cancelled:
                self.store.update(run_id, status="running", started_at=run.get("started_at") or now(),
                                  execution_backend="kubernetes", remote_attempt_id=handle.attempt_id)
        try:
            if cancelled:
                handle.cancel()
            verified = handle.wait(cancelled=lambda: self.stop.is_set() or self.store.get(run_id)["status"] == "cancelled")
            with verified:
                output = self.directory / "runs" / run_id
                prefix = "runs/" + run_id + "/"
                for row in verified.manifest["files"]:
                    if row["path"].startswith(prefix):
                        verified.copy_file(row["path"], output / row["path"][len(prefix):])
                result = verified.result["run"]["result"]
                validate_worker_result(result, run, binding)
                if run.get("capture_mode") != "none":
                    read_manifest(output, {**run, "status": "running"}, require_complete=True)
                with self.proc_lock:
                    if self.stop.is_set() or self.store.get(run_id)['status'] != 'running':
                        raise AttemptFenced('Generic evaluation was cancelled before publication')
                    verified.assert_current()
                    self.store.update(run_id, status="succeeded", finished_at=now(), progress=1,
                                      completed_episodes=run["episodes"], result=result)
                    self.store.log(run_id, "Pod内模型与模拟器执行完成，全部产物已校验并回收。")
        finally:
            if handle.attempt['cleanup_complete']:
                handle.cleanup_inputs()

    def submit(self, spec: RunCreate, key=None, *, submission_origin="run") -> dict:
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        request = spec.model_dump()
        with self.store.submission_lock("run", key) as check:
            existing = self.store.idempotent_run(key, request, submission_origin=submission_origin)
            if existing is not None:
                return existing
            binding = self.prepare(spec)
            if check:
                check()
            run, created = self.store.create(request, self.config(), key, binding, submission_origin=submission_origin)
            if created:
                self.store.log(run["id"], "运行已入队，配置及随机种子已冻结。")
                notify_submission(self.queue, run["id"], self.compute_lock)
            return run

    def cancel(self, run_id: str) -> dict:
        with self.proc_lock:
            run = self.store.get(run_id)
            if run.get("protocol_task_controller_id") and run["status"] not in TERMINAL:
                self.cancel(run["protocol_task_controller_id"])
            if run["status"] in TERMINAL:
                return run
            # Establish the cancellation barrier before stopping the process.
            run = self.store.update(run_id, status="cancelled", finished_at=now())
            if run["status"] != "cancelled":
                return run
            self.store.log(run_id, "用户请求取消，停止当前进程组并保留已有日志。", "warning")
            process = self.processes.get(run_id)
            policy_process = self.policy_processes.get(run_id)
        if process:
            self.terminate(process)
        if policy_process:
            self.terminate(policy_process)
        if run.get("protocol_task_controller") and self.run_handlers.get(PROTOCOL_SOURCE):
            from local_platform.protocol_execution.history_controllers import finalize_controller_children
            finalize_controller_children(self.run_handlers[PROTOCOL_SOURCE], run_id)
        return run

    def _owns_run(self, run_id):
        return (run_id in self.executing or run_id in self.processes or run_id in self.policy_processes
                or run_id in self.execution_leases or run_id in self._pending_execution_cleanup)

    def cleanup_pending(self, run_id):
        with self.proc_lock:
            return self._owns_run(run_id)

    def delete(self, run_id: str) -> dict:
        # Serialize deletion of this attempt while allowing unrelated runs to
        # dispatch or cancel during the native process-ownership check.
        with self.store.submission_lock("delete-run", run_id):
            run = self.store.get(run_id)
            if run.get("source_kind") in NATIVE_SOURCES:
                if run["status"] not in TERMINAL or self.cleanup_pending(run_id):
                    raise HTTPException(409, "运行仍在执行或清理中，请稍后重试")
                native = self._native_execution_service(run["source_kind"])
                if native is None:
                    raise HTTPException(409, "无法确认原生进程的回收状态")
                try:
                    native.assert_stopped(run_id)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
                    raise HTTPException(409, f"无法确认原生进程已回收：{exc}") from exc
            with self.proc_lock:
                if run.get("protocol_task_controller"):
                    with self.store.lock:
                        children = self.store.db.execute(
                            "SELECT id,status FROM runs WHERE json_extract(payload,'$.protocol_task_controller_id')=?",
                            (run_id,)).fetchall()
                    if any(status not in TERMINAL or self._owns_run(child) for child, status in children):
                        raise HTTPException(409, "此任务会话仍有回合在运行或清理")
                if controller := run.get("protocol_task_controller_id"):
                    try:
                        parent = self.store.get(controller)
                    except HTTPException as exc:
                        if exc.status_code != 404:
                            raise
                        parent = {"status": "succeeded"}  # Terminal controller may already be deleted.
                    if parent["status"] not in TERMINAL or self._owns_run(controller):
                        raise HTTPException(409, "基准任务会话尚未结束，不能删除其回合证据")
                if self._owns_run(run_id):
                    raise HTTPException(409, "运行进程仍在执行或清理中，请稍后重试")
                if run.get("source_kind") == "model_generation":
                    raise HTTPException(409, "模型采集尝试属于持久账本，不能删除诊断或发布来源")
                self.store.delete(run_id)
                if run.get("source_kind") == RESOURCE_SOURCE and self.run_handlers.get(RESOURCE_SOURCE):
                    self.run_handlers[RESOURCE_SOURCE].release_run(run_id)
        return {"id": run_id, "deleted": True}

    def _dispatch_run(self, run_id):
        with self.proc_lock:
            try:
                run = self.store.get(run_id)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return
                raise
            if run["status"] in TERMINAL:
                return
            self.executing.add(run_id)
        try:
            self.execute(run_id)
        except Exception as exc:
            self.store.log(run_id, str(exc), "error")
            with self.proc_lock:
                if self.store.get(run_id)['status'] not in TERMINAL:
                    self.store.update(run_id, status="failed", finished_at=now(), error=str(exc))
        finally:
            with self.proc_lock:
                self.executing.discard(run_id)

    @contextmanager
    def policy_session(self, run_id):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued" or run.get("purpose") != "model_evaluation":
            yield None
            return
        output = self.directory / "runs" / run_id
        output.mkdir(parents=True, exist_ok=True)
        config = self.models.policy_config(run)
        if config.get("external_service"):
            from local_platform.external_policy.protocol import write_private
            cancelled = lambda: self.stop.is_set() or self.store.get(run_id)["status"] not in {"queued", "running"}
            with self.models.sessions.session(config, cancel=cancelled) as client_config:
                path = output / "policy-client-private.json"
                write_private(path, client_config)
                yield path
            return
        atomic_private_json(output / "policy-private.json", config)  # Holds the policy bearer token.
        ready = output / "policy-ready-private.json"
        with (output / "policy.log").open("w") as log:
            with self.proc_lock:
                if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                    yield None
                    return
                process = SupervisedProcess([run["execution_binding"]["policy"]["runtime"]["python"], "-u", "-m",
                    "local_platform.models.policy_runtime", "--config", str(output / "policy-private.json"), "--ready-file", str(ready)],
                    cwd=ROOT, env=self.execution_environment(run_id), stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    pass_fds=self.execution_fds(run_id), receipt_path=output / 'policy-cleanup.json',
                    started=lambda child: self.policy_processes.__setitem__(run_id, child))
                self.policy_processes[run_id] = process
            try:
                self.store.log(run_id, "加载已冻结的真实检查点，等待独立策略进程就绪。")
                deadline = time.monotonic() + (1800 if "vla_key" in config else 30)
                while not ready.exists():
                    if process.poll() is not None:
                        raise RuntimeError("策略进程启动失败：" + (output / "policy.log").read_text()[-2000:])
                    if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                        raise RuntimeError("等待策略就绪期间运行已停止")
                    if time.monotonic() > deadline:
                        raise RuntimeError("独立策略进程启动超时")
                    time.sleep(.05)
                identity = bounded_json(ready)
                if identity["manifest_sha256"] != run["execution_binding"]["policy"]["model_manifest_sha256"]:
                    raise RuntimeError("就绪策略进程的模型身份不一致")
                integration = config.get("integration_plan")
                if integration and (identity.get("protocol_version") != "2.0.0"
                                    or identity.get("integration_plan_sha256") != integration["sha256"]
                                    or identity.get("input_profile_id") != integration["input_profile"]
                                    or identity.get("output_profile_id") != integration["output_profile"]):
                    raise RuntimeError("就绪策略进程的适配协议或冻结计划不一致")
                client_config = {key: config[key] for key in ("scope", "binding", "token")}
                client_config.update(endpoint=identity["endpoint"], model_identity=run["execution_binding"]["policy"])
                if integration:
                    client_config["integration_plan"] = integration
                client_config["validation"] = identity.get("validation")
                path = output / "policy-client-private.json"
                atomic_private_json(path, client_config)
                yield path
            finally:
                self.terminate(process)
                with self.proc_lock:
                    self.policy_processes.pop(run_id, None)

    def _native_execution_service(self, source):
        return self.run_handlers.get(source) if source in NATIVE_SOURCES else None

    def _release_native_execution(self, run_id, outcome):
        # Failed cleanup retains the lease and the owner FD until an explicit
        # shutdown retry proves that every worker/model process has exited.
        self._pending_execution_cleanup[run_id] = outcome
        service = self._native_execution_service(self.store.get(run_id).get("source_kind"))
        if service is None:
            raise RuntimeError("独立原生执行服务缺失，无法确认进程已退出")
        service.assert_stopped(run_id)
        with self.proc_lock:
            lease = self.execution_leases[run_id]
        from local_platform.execution_capacity import InheritedLeaseBusy
        waiting = False
        while True:
            try:
                lease.release(outcome=outcome)
                break
            except InheritedLeaseBusy:
                if not waiting:
                    self.store.log(run_id, "原生进程组已退出，等待继承容量锁的辅助进程结束。", "warning")
                    waiting = True
                # Preserve the lock and keep stop/control requests responsive.
                # Identity, permission and other cleanup errors still propagate.
                if self.stop.wait(.2):
                    raise
        with self.proc_lock:
            self.execution_leases.pop(run_id)
            self._pending_execution_cleanup.pop(run_id)

    def _release_generic_execution(self, run_id, outcome):
        with self.proc_lock:
            self._pending_execution_cleanup[run_id] = outcome
            if run_id in self.processes or run_id in self.policy_processes:
                raise RuntimeError('运行子进程仍未回收，执行资源保持占用')
            lease = self.execution_leases[run_id]
        if self.run_handlers.get(RESOURCE_SOURCE) is not None:
            probes = self.run_handlers[RESOURCE_SOURCE].bindings.leases
            with probes.owner_gate.lock:
                if lease.id in probes.processes:
                    raise RuntimeError('运行时检查子进程仍未回收，执行资源保持占用')
        # Inherited helpers may still own the descriptor even after the tracked
        # process tree exits. Preserve this attempt for an explicit close retry.
        lease.release(outcome=outcome)
        with self.proc_lock:
            self.execution_leases.pop(run_id)
            self._pending_execution_cleanup.pop(run_id)

    def execute(self, run_id: str):
        from local_platform.native.resource_requirements import run_mode
        requested = self.store.get(run_id)
        if getattr(self, "cluster_execution", None) is not None:
            if requested.get("source_kind") in {None, "generic_run"}:
                return self._execute_cluster(run_id)
            if requested.get("source_kind") == RESOURCE_SOURCE:
                if self.run_handlers.get(RESOURCE_SOURCE) is None:
                    raise RuntimeError("固定资源评估服务未装配")
                return self.run_handlers[RESOURCE_SOURCE].execute_cluster(run_id)
            if requested.get("source_kind") not in NATIVE_SOURCES:
                raise RuntimeError("该评测入口尚无完整的云端模型与模拟器共置合同；禁止回退本机执行，请使用独立原生入口并重新冻结计划")
            native_service = self._native_execution_service(requested["source_kind"])
            if native_service is None:
                raise RuntimeError("独立原生执行服务未装配")
            native_service.prepare_run(run_id)
            native_service.execute_environment(run_id)
            return
        mode = run_mode(requested)
        from local_platform.vla.resources import minimum_model_vram
        source = requested.get("source_kind")
        registered_model = (source in {"libero_native", "qualified_composed_instances"}
            or source in {None, "generic_run"} and requested.get("purpose") == "model_evaluation")
        # Other native services expose image-owned catalog checkpoint IDs. They
        # are not ModelControl registrations and have no declared VRAM minimum.
        model = (self.models.model(requested["model_id"]) if registered_model and mode == "gpu" and requested.get("model_id")
                 and not str(requested["model_id"]).startswith("mv_") else {})
        lease = self.compute_lock.claim("run", run_id, mode=mode, workload="execution",
            minimum_gpu_memory_mib=minimum_model_vram(model),
            cancel=lambda: self.stop.is_set() or self.store.get(run_id)["status"] != "queued")
        if lease is None:
            return
        with self.proc_lock:
            self.execution_leases[run_id] = lease
            self.store.update(run_id, execution_capacity={"mode": lease.mode,
                "gpu_uuid": lease.gpu_uuid, "cpu_slots": lease.cpu_slots, "lease_id": lease.id,
                "fencing_token": lease.fencing_token})
        outcome, external_cleanup_pending = "failed", False
        source = self.store.get(run_id).get("source_kind")
        try:
            lease.assert_current()
            if self.stop.is_set() or self.store.get(run_id)["status"] != "queued":
                return
            resource = self.run_handlers.get(RESOURCE_SOURCE) if source == RESOURCE_SOURCE else None
            if source == "model_generation":
                raise RuntimeError("通用模型采集合成已退役；旧任务仅保留审计与已发布产物")
            if source == "protocol_cases":
                raise RuntimeError("旧 LIBERO 案例执行已退役，请使用原生 v2 新任务")
            if source in NATIVE_SOURCES:
                native_service = self._native_execution_service(source)
                if native_service is None:
                    raise RuntimeError("独立原生执行服务未装配")
                native_service.prepare_run(run_id)
                native_service.execute_environment(run_id)
            else:
                if resource:
                    resource.prepare_run(run_id)
                with self.policy_session(run_id) as policy_config:
                    if resource:
                        resource.execute_environment(run_id, policy_config)
                    else:
                        self.execute_environment(run_id, policy_config)
            lease.assert_current()
            status = self.store.get(run_id)["status"]
            outcome = {"succeeded": "completed", "cancelled": "cancelled", "interrupted": "interrupted"}.get(status, "failed")
        except Exception as exc:
            from local_platform.external_policy import ExternalCleanupPending
            if isinstance(exc, ExternalCleanupPending):
                self.models.cleanup.hold(lease, exc.session_ids)
                external_cleanup_pending = True
            raise
        finally:
            if source == PROTOCOL_SOURCE and self.run_handlers.get(PROTOCOL_SOURCE):
                from local_platform.protocol_execution.history_controllers import finalize_controller_children
                finalize_controller_children(self.run_handlers[PROTOCOL_SOURCE], run_id)
            if source in NATIVE_SOURCES:
                self._release_native_execution(run_id, outcome)
            else:
                if not external_cleanup_pending:
                    self._release_generic_execution(run_id, outcome)
                else:
                    with self.proc_lock:
                        self.execution_leases.pop(run_id, None)

    def execute_environment(self, run_id: str, policy_config=None):
        run = self.store.get(run_id, private=True)
        if run["status"] != "queued":
            return
        output = self.directory / "runs" / run_id
        output.mkdir(parents=True, exist_ok=True)
        spec = RunCreate.model_validate({name: run[name] for name in RunCreate.model_fields if name in run}).model_dump()
        binding = run.get("execution_binding")
        if binding and binding.get("task_manifest_sha256"):
            if manifest_digest(spec["benchmark_id"]) != binding["task_manifest_sha256"]:
                raise RuntimeError("任务清单在排队期间已改变，请重新提交")
            spec["task_manifest_sha256"] = binding["task_manifest_sha256"]
        if binding and binding.get("source_path"):
            spec["source_path"] = binding["source_path"]
        (output / "spec.json").write_text(encode(spec), encoding="utf-8")
        if not binding or not run.get("_command_prefix") or not run.get("_expected_versions"):
            raise RuntimeError("历史运行缺少冻结执行身份，请新建运行")
        argv = run["_command_prefix"] + ["--spec", str(output / "spec.json"), "--output-dir", str(output)]
        if policy_config:
            argv += ["--policy-config", str(policy_config)]
        env = allowed_environment()
        env.update(PYTHONUNBUFFERED="1")
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        if binding.get("rpc_overlay"):
            from local_platform.benchmarks.rpc import configure_rpc_overlay
            configure_rpc_overlay(binding["rpc_overlay"], env)
        if spec["capture_mode"] == "video":
            import imageio_ffmpeg
            env["SIM_PLATFORM_FFMPEG"] = imageio_ffmpeg.get_ffmpeg_exe()
        env = self.execution_environment(run_id, env)
        verify_execution_binding(binding, run["_expected_versions"], env)
        self.store.log(run_id, "启动冻结的独立本地执行器：" + " ".join(argv))
        with self.proc_lock:
            if self.store.get(run_id)["status"] != "queued" or self.stop.is_set():
                return
            self.store.update(run_id, status="running", started_at=now())
            process = SupervisedProcess(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace",
                                       start_new_session=True, bufsize=1, pass_fds=self.execution_fds(run_id),
                                       receipt_path=self.directory / 'runs' / run_id / 'worker-cleanup.json',
                                       started=lambda child: self.processes.__setitem__(run_id, child))
            self.processes[run_id] = process
        lines: queue.Queue[str | None] = queue.Queue()

        def read_output():
            assert process.stdout is not None
            with process.stdout:
                for line in process.stdout:
                    lines.put(line.rstrip())
            lines.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        deadline = time.monotonic() + spec["max_wall_seconds"]
        completed = 0
        recent: list[str] = []
        try:
            with (output / "worker.log").open("w", encoding="utf-8") as logfile:
                while True:
                    if time.monotonic() > deadline:
                        self.terminate(process)
                        raise RuntimeError(f"运行超过 {spec['max_wall_seconds']} 秒预算，已终止执行器")
                    try:
                        line = lines.get(timeout=0.25)
                    except queue.Empty:
                        if self.stop.is_set() or process.poll() is not None:
                            self.terminate(process)
                        continue
                    if line is None:
                        break
                    logfile.write(line + "\n")
                    logfile.flush()
                    if not line:
                        continue
                    recent = (recent + [line])[-8:]
                    try:
                        event = json.loads(line)
                    except (ValueError, TypeError):
                        event = {"type": "log", "message": line}
                    if not isinstance(event, dict):
                        event = {"type": "log", "message": line}
                    kind = event.get("type")
                    if kind == "episode":
                        completed = min(completed + 1, spec["episodes"])
                        self.store.update(run_id, completed_episodes=completed, progress=completed / spec["episodes"])
                        self.store.log(run_id, f"Episode {completed}/{spec['episodes']} · reward={event.get('reward', '—')} · steps={event.get('steps', '—')}")
                    elif kind == "progress":
                        count = min(int(event.get("completed_episodes", completed)), spec["episodes"])
                        self.store.update(run_id, completed_episodes=count, progress=count / spec["episodes"])
                    elif kind != "result":
                        self.store.log(run_id, str(event.get("message", line)), event.get("level", "info"))
            code = process.wait(timeout=10)
            if self.store.get(run_id)["status"] in TERMINAL:
                return
            if code:
                raise RuntimeError(f"本地执行器退出码 {code}：" + "\n".join(recent)[-1500:])
            result_path = output / "result.json"
            if not result_path.is_file() or result_path.stat().st_size > 32 * 1024 * 1024:
                raise RuntimeError("执行器未生成有效结果文件")
            result = json.loads(result_path.read_text())
            validate_worker_result(result, {**spec, "_policy_epoch": run.get("_policy_epoch")}, binding)
            if binding.get("policy", {}).get("integration_plan"):
                from local_platform.evaluation.results import verify_integrated_trace
                verify_integrated_trace(output / "policy-actions.jsonl", result)
            if spec["capture_mode"] != "none":
                read_manifest(output, {**spec, "status": "running"}, require_complete=True)
            self.execution_fds(run_id)  # Fence result publication under the owning lease.
            self.store.update(run_id, status="succeeded", finished_at=now(), progress=1,
                              completed_episodes=spec["episodes"], result=result)
            self.store.log(run_id, "真实环境验证完成，结果及来源信息已写入本地存储。")
        finally:
            self.terminate(process)
            reader.join(timeout=1)
            with self.proc_lock:
                self.processes.pop(run_id, None)
