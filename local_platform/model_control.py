"""Persistent local checkpoint registry and supervised training jobs.

This control plane copies bounded artifacts and invokes validation processes;
it never imports a model adapter or deserializes model weights.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
POLICY_PYTHON = str(ROOT / ".venv/bin/python")
POLICY_PACKAGES = ("numpy", "safetensors", "grpcio", "protobuf")
TRAINING_PACKAGES = (*POLICY_PACKAGES, "gymnasium", "mujoco")
TRAINING_CONFIG_KEYS = ("iterations", "population", "episodes_per_candidate", "seed", "max_wall_seconds", "max_env_steps")
PROTOCOL = {"id": "inverted-pendulum-baseline.v1", "benchmark_id": "mujoco", "task_id": "InvertedPendulum-v5",
            "backend_id": "mujoco", "episodes": 10, "max_steps": 200, "seed": 100000,
            "metric": "survival_to_horizon", "success_definition": "No native termination during 200 control steps",
            "kind": "NATIVE_PLATFORM_PROTOCOL", "io_profile_id": "inverted-pendulum-state-v1"}


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def atomic_json(path, value):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(canonical(value))
    temp.replace(path)


def bounded_json(path, maximum=1024 * 1024):
    with path.open("rb") as stream:
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError("JSON artifact exceeds its size budget")
    return json.loads(value)


def policy_runtime_identity():
    files = [ROOT / "local_platform" / name for name in
             ("policy_adapter.py", "policy_runtime.py", "policy_client.py", "rpc/policy_pb2.py", "rpc/policy_pb2_grpc.py")]
    return {"deployment": "local_process", "python": POLICY_PYTHON, "python_version": sys.version.split()[0],
            "versions": {name: importlib.metadata.version(name) for name in POLICY_PACKAGES},
            "code_sha256": digest({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in files})}


def training_runtime_identity(python=POLICY_PYTHON):
    # Probe the interpreter we will launch, without importing native engines or a model.
    probe = subprocess.run([python, "-I", "-c",
        "import importlib.metadata,json,sys; print(json.dumps({'python':sys.executable,"
        "'python_version':sys.version.split()[0],'versions':{name:importlib.metadata.version(name) "
        "for name in sys.argv[1:]}}))", *TRAINING_PACKAGES],
        capture_output=True, text=True, timeout=10, check=True)
    identity = json.loads(probe.stdout)
    files = [ROOT / "local_platform" / name for name in (
        "model_control.py", "training_job_worker.py", "training_env.py", "training_client.py", "trainer.py",
        "policy_adapter.py", "rpc/simulation_pb2.py", "rpc/simulation_pb2_grpc.py")]
    identity["code_sha256"] = digest({str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in files})
    return identity


def verify_training_binding(job):
    fixed = job.get("execution_binding", {})
    if fixed.get("configuration_sha256") != digest({key: job[key] for key in TRAINING_CONFIG_KEYS}):
        raise RuntimeError("冻结训练配置已改变或缺失，请重新创建训练")
    runtime = fixed.get("runtime", {})
    if not runtime.get("python") or training_runtime_identity(runtime["python"]) != runtime:
        raise RuntimeError("冻结训练代码、解释器或依赖版本已改变，请重新创建训练")


def validate_training_artifacts(job, report, weights, folder):
    """Bind the native trainer's report to this job, its RPC epoch and exact bytes."""
    expected = {"status": "complete", "algorithm": "linear-tanh-v1", "optimizer": "cross-entropy-method",
                "model_kind": "continuous_control_baseline", "task_id": "InvertedPendulum-v5",
                "io_profile_id": "inverted-pendulum-state-v1", "weights": "weights.safetensors",
                "golden": "golden.json", "evaluation_seed_minimum": 100000,
                **{key: job[key] for key in ("iterations", "population", "episodes_per_candidate")}}
    if any(report.get(key) != value for key, value in expected.items()):
        raise RuntimeError("训练报告任务、算法或配置与冻结任务不一致")
    if report.get("weights_sha256") != hashlib.sha256(weights).hexdigest():
        raise RuntimeError("训练报告权重 SHA 与待注册文件不一致")
    ready = bounded_json(folder / "ready-private.json")
    environment = bounded_json(folder / "environment-private.json")
    trainer = bounded_json(folder / "trainer-private.json")
    shard = ready.get("shard", {})
    expected_scope = {"project_id": "local-default", "session_id": job["id"], "shard_id": "shard-0"}
    if (any(shard.get(key) != value for key, value in expected_scope.items())
            or not isinstance(shard.get("worker_epoch"), str) or not shard["worker_epoch"]
            or report.get("shard") != shard or trainer.get("shard") != shard
            or any(environment.get(key) != value for key, value in shard.items())):
        raise RuntimeError("训练报告的任务或环境 epoch 身份不一致")
    endpoint = ready.get("endpoint", "")
    if (not isinstance(endpoint, str) or not endpoint.startswith("127.0.0.1:")
            or report.get("environment_endpoint") != endpoint or trainer.get("endpoint") != endpoint
            or ready.get("task_id") != expected["task_id"] or ready.get("num_envs") != 1 or ready.get("horizon") != 200
            or environment.get("num_envs") != 1 or environment.get("horizon") != 200
            or any(trainer.get(key) != job[key] for key in TRAINING_CONFIG_KEYS)
            or any(environment.get(key) != job[key] for key in ("max_wall_seconds", "max_env_steps"))):
        raise RuntimeError("训练运行配置或环境端点与冻结任务不一致")
    if (type(report.get("trainer_pid")) is not int or report["trainer_pid"] <= 0
            or type(ready.get("pid")) is not int or ready["pid"] <= 0 or ready["pid"] == report["trainer_pid"]
            or report.get("environment_modules_loaded_in_trainer") is not False):
        raise RuntimeError("训练报告未证明独立训练与环境进程")
    seed, repeats, iterations = job["seed"], job["episodes_per_candidate"], job["iterations"]
    seeds = list(range(seed, seed + (iterations + 1) * repeats))
    if (seeds[-1] >= 100000 or report.get("training_seeds") != seeds
            or report.get("training_check_seeds") != list(range(seed, seed + repeats))):
        raise RuntimeError("训练报告随机种子与冻结训练范围不一致")
    transitions, updates = report.get("actual_transitions"), report.get("parameter_updates")
    expected_episodes = (iterations * job["population"] + 2) * repeats
    epochs = report.get("epochs")
    if (report.get("parameters_changed") is not True or type(updates) is not int or not 1 <= updates <= iterations
            or type(transitions) is not int or not expected_episodes <= transitions <= min(job["max_env_steps"], expected_episodes * 200)
            or report.get("episodes") != expected_episodes or not isinstance(epochs, list) or len(epochs) != iterations):
        raise RuntimeError("训练报告缺少有效参数更新或实际环境采样证据")
    previous = 0
    for index, epoch in enumerate(epochs):
        count = epoch.get("actual_transitions")
        if (epoch.get("iteration") != index + 1
                or epoch.get("seeds") != list(range(seed + (index + 1) * repeats, seed + (index + 2) * repeats))
                or type(epoch.get("parameters_changed")) is not bool
                or type(count) is not int or not previous < count < transitions):
            raise RuntimeError("训练迭代记录与冻结任务不一致")
        previous = count
    if sum(epoch["parameters_changed"] for epoch in epochs) != updates:
        raise RuntimeError("训练参数更新次数与迭代记录不一致")
    canonical(report)  # Reject NaN/Infinity in diagnostics before publication.


class _ThreadExecutionLease:
    """Compatibility for isolated callers that explicitly provide a thread lock.

    The real Manager always supplies ExecutionCapacity; a failed capacity claim
    must never fall back to this process-local lock.
    """
    pass_fds = ()

    def __init__(self, lock):
        self.lock = lock
        self.released = False

    def assert_current(self):
        if self.released:
            raise RuntimeError("Execution lease has already been released")

    def release(self, outcome):
        if not self.released:
            self.released = True
            self.lock.release()


def _claim_execution_lease(capacity, scope, identifier, cancel):
    if hasattr(capacity, "claim"):
        return capacity.claim(scope, identifier, mode="exclusive", cancel=cancel)
    while not cancel():
        if capacity.acquire(timeout=.25):
            lease = _ThreadExecutionLease(capacity)
            if cancel():
                lease.release("cancelled")
                return None
            return lease
    return None


def _execution_pass_fds(capacity, lease):
    return tuple(dict.fromkeys((*getattr(capacity, "owner_pass_fds", ()), *lease.pass_fds)))


def _reap_execution(models, processes, pending, identifier, process, lease, outcome):
    """Keep a retryable lease when descendant termination is unproven."""
    try:
        if process is not None:
            models.terminate(process)
            if process.stdout:
                process.stdout.close()
    except Exception:
        with models.lock:
            pending[identifier] = (process, lease, outcome)
        raise
    try:
        lease.release(outcome)
    except Exception:
        # The leader may be gone while an inherited child still holds the
        # lease, or this owner may have lost its fence. Keep the unreleased
        # attempt for recovery; never treat a failed release as free capacity.
        with models.lock:
            if process is not None:
                processes[identifier] = process
            pending[identifier] = (process, lease, outcome)
        raise
    with models.lock:
        processes.pop(identifier, None)
        pending.pop(identifier, None)


class ModelControl:
    def __init__(self, directory: Path, terminate, compute_lock=None):
        self.directory, self.terminate = directory, terminate
        self.lock = threading.RLock()
        self.db = sqlite3.connect(directory / "models.sqlite3", check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS training_jobs(id TEXT PRIMARY KEY,payload TEXT NOT NULL);""")
        self.db.commit()
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.processes = {}
        self._pending_execution_cleanup = {}
        self.thread = None
        from .vla.control import PretrainedControl
        self.compute_lock = compute_lock if compute_lock is not None else threading.Lock()
        self.pretrained = PretrainedControl(self, self.compute_lock)
        self.robotwin_registry = None

    def _save(self, table, item):
        assert table in {"models", "training_jobs"}
        with self.lock, self.db:
            self.db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?)", (item["id"], canonical(item)))
        return item

    def _get(self, table, identifier):
        assert table in {"models", "training_jobs"}
        with self.lock:
            row = self.db.execute(f"SELECT payload FROM {table} WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "模型或训练任务不存在")
        return json.loads(row[0])

    def list(self, table="models"):
        assert table in {"models", "training_jobs"}
        with self.lock:
            rows = self.db.execute(f"SELECT payload FROM {table} ORDER BY rowid DESC LIMIT 200").fetchall()
        values = [json.loads(row[0]) for row in rows]
        return [self._model_view(value) for value in values] if table == "models" else values

    def _model_view(self, model):
        if self.robotwin_registry is not None and self.robotwin_registry.owns(model):
            return self.robotwin_registry.model(model["id"])
        return model

    def model(self, identifier):
        return self._model_view(self._get("models", identifier))

    def training(self, identifier):
        return self._get("training_jobs", identifier)

    def register(self, name, weights: bytes, training=None, training_job_id=None, training_report=None,
                 execution_lease=None):
        model_id = uuid.uuid4().hex[:16]
        owned = execution_lease is None
        lease = execution_lease or _claim_execution_lease(
            self.compute_lock, "model_validation", model_id, self.stop.is_set)
        if lease is None:
            raise RuntimeError("服务停止，未启动模型验证")
        outcome = "failed"
        try:
            lease.assert_current()
            model = self._register(model_id, name, weights, training, training_job_id, training_report, lease)
            outcome = "completed" if model["status"] == "READY" else "failed"
            return model
        finally:
            if owned:
                lease.release(outcome)

    def _register(self, model_id, name, weights, training, training_job_id, training_report, lease):
        if training_job_id and training_report is None:
            raise ValueError("Training publication requires the validated training report")
        if not 0 < len(weights) <= 1024 * 1024:
            raise HTTPException(422, "本地线性策略权重必须为 1 MiB 以内的 safetensors 文件")
        folder = self.directory / "models" / model_id
        folder.mkdir(parents=True)
        manifest = {"id": model_id, "name": name, "created_at": now(), "algorithm": "linear-tanh-v1",
                    "task_id": PROTOCOL["task_id"], "io_profile_id": PROTOCOL["io_profile_id"],
                    "weights_sha256": hashlib.sha256(weights).hexdigest(), "training": training or {"source": "user_import"}}
        (folder / "weights.safetensors").write_bytes(weights)
        atomic_json(folder / "manifest.json", manifest)
        model = dict(manifest, status="VALIDATING", manifest_sha256=digest(manifest), validation=None,
                     model_kind="continuous_control_baseline", error=None)
        with self.lock:
            lease.assert_current()
            self._save("models", model)
        try:
            validation = subprocess.run([POLICY_PYTHON, "-m", "local_platform.model_validate", "--weights",
                str(folder / "weights.safetensors"), "--manifest", str(folder / "manifest.json"),
                "--output", str(folder / "validation.json")], cwd=ROOT, capture_output=True, text=True, timeout=30,
                pass_fds=_execution_pass_fds(self.compute_lock, lease))
            report = bounded_json(folder / "validation.json")
            if validation.returncode or not report.get("valid"):
                raise ValueError(report.get("error") or validation.stderr[-1500:] or "模型验证失败")
            if report.get("weights_sha256") != manifest["weights_sha256"] or report.get("manifest_sha256") != model["manifest_sha256"]:
                raise ValueError("模型验证报告的身份与注册记录不符")
            model.update(status="READY", validation=report)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            model.update(status="REJECTED", error=str(exc))
        with self.lock:
            lease.assert_current()
            if training_job_id:
                job = self.training(training_job_id)
                if job["status"] != "running" or self.stop.is_set():
                    model.update(status="REJECTED", error="训练已停止，未发布检查点")
                elif model["status"] == "READY":
                    # Publish both records under one cancellation barrier and one DB commit.
                    # Calling _save twice would commit the READY model before the job.
                    job.update(status="succeeded", progress=1, model_id=model_id, report=training_report, finished_at=now())
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO models VALUES(?,?)", (model_id, canonical(model)))
                        self.db.execute("INSERT OR REPLACE INTO training_jobs VALUES(?,?)", (training_job_id, canonical(job)))
                    return model
            return self._save("models", model)

    def evaluation_binding(self, identifier, task_id=None, init_state_index=0, episodes=1):
        model = self.model(identifier)
        if "robotwin-aloha-agilex-joint.v1" in (model.get("execution_profile"), model.get("io_profile_id")):
            raise HTTPException(409, "RoboTwin 双臂模型必须通过独立的官方 v2 计划入口执行")
        if model["status"] != "READY":
            raise HTTPException(409, "仅 READY 模型可创建评测")
        folder = self.directory / "models" / identifier
        manifest = bounded_json(folder / "manifest.json", 65536)
        if digest(manifest) != model["manifest_sha256"]:
            raise HTTPException(409, "已注册模型 manifest 被更改，请重新注册")
        from .vla.control import evaluation_protocol, runtime_identity
        try:
            protocol = evaluation_protocol(model, task_id, init_state_index, episodes)
            runtime = runtime_identity(model["algorithm"]) if model.get("model_kind") == "vision_language_action" else policy_runtime_identity()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, str(exc)) from exc
        if model.get("model_kind") == "vision_language_action" and runtime != manifest.get("runtime"):
            raise HTTPException(409, "模型验证后代码或运行环境已改变，请重新验证")
        if model.get("model_kind") == "vision_language_action":
            from .vla.artifacts import validate_installation
            from .vla.catalog import paths
            try:
                installed, weights = validate_installation(paths(model["algorithm"])["checkpoint_dir"], model["algorithm"])
                if weights != manifest["weights_sha256"] or digest(installed) != manifest["installation_sha256"]:
                    raise ValueError("模型安装清单与注册身份不一致")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise HTTPException(409, "模型文件缺失或已改变，请重新验证：" + str(exc)) from exc
        return {"model_id": identifier, "model_manifest_sha256": model["manifest_sha256"],
                "weights_sha256": model["weights_sha256"], "protocol": protocol,
                "protocol_sha256": digest(protocol), "runtime": runtime}

    def policy_config(self, run):
        fixed = run["execution_binding"]["policy"]
        model = self.model(fixed["model_id"])
        if "robotwin-aloha-agilex-joint.v1" in (model.get("execution_profile"), model.get("io_profile_id")):
            raise RuntimeError("RoboTwin 双臂模型必须通过独立的官方 v2 计划入口执行")
        from .vla.control import runtime_identity
        vla = model.get("model_kind") == "vision_language_action"
        runtime = runtime_identity(model["algorithm"]) if vla else policy_runtime_identity()
        if runtime != fixed["runtime"]:
            raise RuntimeError("冻结策略运行时或代码已改变，请重新创建评测")
        if model["status"] != "READY" or model["manifest_sha256"] != fixed["model_manifest_sha256"]:
            raise RuntimeError("冻结模型身份不可用")
        folder = self.directory / "models" / model["id"]
        config = {"weights_path": str(folder / "weights.safetensors"), "manifest_path": str(folder / "manifest.json"),
                "scope": {"project_id": "local-default", "run_id": run["id"], "attempt_id": "attempt-1",
                          "shard_id": "shard-0", "policy_epoch": run["_policy_epoch"]},
                "binding": {"model_id": model["id"], "model_manifest_sha256": model["manifest_sha256"],
                            "policy_runtime_release_id": "local-vla-policy.v1" if vla else "local-numpy-policy.v1",
                            "policy_adapter_release_id": model["algorithm"] if vla else "linear-tanh.v1",
                            "io_profile_id": fixed["protocol"]["io_profile_id"], "execution_profile_id": fixed["protocol"]["id"]},
                "token": secrets.token_urlsafe(32), "max_contexts": 1, "max_episode_commands": fixed["protocol"]["max_steps"],
                "max_prediction_compute_ms": 300000 if vla else 1000, "rpc_wait_timeout_ms": 5000,
                "recovery_deadline_ms": 600000 if vla else 60000}
        if vla:
            config["vla_key"] = model["algorithm"]
            config["startup_timeout_seconds"] = 1800
        if fixed.get("integration_plan"):
            from .integration import verify_binding
            verify_binding(fixed["integration_plan"], require_current=True)
            config["integration_plan"] = fixed["integration_plan"]
            config["binding"]["policy_runtime_release_id"] = "local-vla-policy.v3"
        return config

    def start(self):
        from .robotwin_execution.model_registry import owns_model as robotwin_owned
        for job in self.list("training_jobs"):
            if job["status"] in {"queued", "running"}:
                job.update(status="failed", error="服务已重启，训练中断；不会自动重复更新参数。", finished_at=now())
                self._save("training_jobs", job)
        for model in self.list():
            if model["status"] == "VALIDATING" and not robotwin_owned(model):
                model.update(status="REJECTED", error="服务重启时验证中断，请重新注册")
                self._save("models", model)
        self.thread = threading.Thread(target=self.dispatch, daemon=True, name="local-training")
        self.thread.start()
        self.pretrained.start()

    def close(self):
        self.stop.set()
        errors = []
        try:
            self.pretrained.close()
        except Exception as exc:
            errors.append(exc)
        with self.lock:
            active = list(self.processes.items())
        for identifier, process in active:
            self._update_job(identifier, status="failed", error="服务停止，训练中断", finished_at=now())
            try:
                self.terminate(process)
            except Exception as exc:
                errors.append(exc)
        self.queue.put(None)
        if self.thread:
            self.thread.join(timeout=10)
        with self.lock:
            pending = list(self._pending_execution_cleanup.items())
        for identifier, (process, lease, outcome) in pending:
            _reap_execution(self, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)
        if (self.processes or self.pretrained.processes or self._pending_execution_cleanup
                or self.pretrained._pending_execution_cleanup or (self.thread and self.thread.is_alive())):
            raise errors[-1] if errors else RuntimeError("训练子进程尚未完成回收")

    def _update_job(self, identifier, execution_lease=None, **changes):
        with self.lock:
            if execution_lease is not None:
                execution_lease.assert_current()
            job = self.training(identifier)
            if job["status"] in {"succeeded", "failed", "cancelled"}:
                return job
            job.update(changes)
            return self._save("training_jobs", job)

    def submit_training(self, config):
        if config["seed"] + (config["iterations"] + 3) * config["episodes_per_candidate"] >= 100000:
            raise HTTPException(422, "训练随机种子范围必须小于 100000，并与正式评测分离")
        binding = {"runtime": training_runtime_identity(),
                   "configuration_sha256": digest({key: config[key] for key in TRAINING_CONFIG_KEYS})}
        job = dict(config, id=uuid.uuid4().hex[:16], created_at=now(), status="queued", progress=0,
                   logs=[], error=None, model_id=None, started_at=None, finished_at=None, execution_binding=binding)
        self._save("training_jobs", job)
        self.queue.put(job["id"])
        return job

    def cancel(self, identifier):
        job = self._update_job(identifier, status="cancelled", finished_at=now())
        with self.lock:
            process = self.processes.get(identifier)
        if process:
            self.terminate(process)
        return job

    def dispatch(self):
        while not self.stop.is_set():
            identifier = self.queue.get()
            if identifier is None:
                break
            try:
                self.execute(identifier)
            except Exception:
                # execute records failures while its lease is current. A stale
                # owner must leave recovery and terminal writes to its successor.
                logging.getLogger(__name__).exception("Training execution failed: %s", identifier)

    def execute(self, identifier):
        job = self.training(identifier)
        if job["status"] != "queued":
            return
        cancelled = lambda: self.stop.is_set() or self.training(identifier)["status"] != "queued"
        lease = _claim_execution_lease(self.compute_lock, "training", identifier, cancelled)
        if lease is None:
            return
        process = None
        outcome = "failed"
        try:
            lease.assert_current()
            verify_training_binding(job)
            folder = self.directory / "training" / identifier
            folder.mkdir(parents=True)
            atomic_json(folder / "config.json", job)
            with self.lock:
                if cancelled():
                    outcome = "cancelled"
                    return
                lease.assert_current()
                pass_fds = _execution_pass_fds(self.compute_lock, lease)
                environment = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
                environment.pop("SIM_PLATFORM_EXECUTION_PASS_FDS", None)
                if pass_fds:
                    environment["SIM_PLATFORM_EXECUTION_PASS_FDS"] = json.dumps(pass_fds)
                process = subprocess.Popen([job["execution_binding"]["runtime"]["python"], "-u", "-m", "local_platform.training_job_worker",
                    "--config", str(folder / "config.json"), "--output-dir", str(folder)], cwd=ROOT,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
                    env=environment, pass_fds=pass_fds)
                self.processes[identifier] = process
                self._update_job(identifier, execution_lease=lease, status="running", started_at=now())
            lines = queue.Queue()
            def read():
                for line in process.stdout:
                    lines.put(line)
                lines.put(None)
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            deadline = time.monotonic() + job["max_wall_seconds"] + 30
            log = []
            with (folder / "worker.log").open("w") as stream:
                while True:
                    if time.monotonic() > deadline:
                        raise RuntimeError("训练超过墙钟预算")
                    try:
                        line = lines.get(timeout=.25)
                    except queue.Empty:
                        if self.stop.is_set():
                            break
                        continue
                    if line is None:
                        break
                    stream.write(line); stream.flush()
                    log = (log + [line.strip()[:3000]])[-100:]
                    changes = {"logs": log}
                    try:
                        event = json.loads(line)
                        if event.get("type") == "progress":
                            changes["progress"] = min(1, max(0, float(event.get("progress", 0))))
                    except (ValueError, TypeError):
                        pass
                    self._update_job(identifier, execution_lease=lease, **changes)
            code = process.wait(timeout=10)
            if self.training(identifier)["status"] in {"failed", "cancelled"} or self.stop.is_set():
                outcome = "cancelled"
                return
            if code:
                raise RuntimeError(f"训练进程退出码 {code}：" + "\n".join(log[-5:]))
            report = bounded_json(folder / "training.json")
            weights_path = folder / "weights.safetensors"
            with weights_path.open("rb") as stream:
                weights = stream.read(1024 * 1024 + 1)
            validate_training_artifacts(job, report, weights, folder)
            verify_training_binding(job)
            lease.assert_current()
            model = self.register(job["name"], weights, {"source": "local_cem_grpc", "job_id": identifier,
                "report_sha256": digest(report), "seed": job["seed"], "execution_binding": job["execution_binding"]},
                training_job_id=identifier, training_report=report, execution_lease=lease)
            if model["status"] != "READY":
                raise RuntimeError(model["error"] or "训练权重未通过注册验证")
            outcome = "completed"
        except Exception as exc:
            result = self._update_job(identifier, execution_lease=lease, status="failed", error=str(exc)[-3000:], finished_at=now())
            if result["status"] == "cancelled":
                outcome = "cancelled"
            raise
        finally:
            _reap_execution(self, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)
