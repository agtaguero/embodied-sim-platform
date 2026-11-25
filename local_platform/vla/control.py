"""Supervised registration for the three fixed public checkpoints, without ML imports."""
from local_platform.persistence.business_queue import notify_submission
from local_platform.qualification_requests import local_qualification_request
import json
import queue
import subprocess
import threading
from local_platform.worker_resources import DispatchPool
import time
import uuid

from fastapi import HTTPException

from local_platform.native.leases import execution_pass_fds as _execution_pass_fds, reap_execution as _reap_execution
from local_platform.native.serde import atomic_json, bounded_json, digest, now
from .artifacts import IncompleteInstallationError, validate_installation, verify_source, file_sha256
from .catalog import observation_fixture, MODELS, PUBLIC_PRETRAINED, ROOT, paths, owns_model
from .source_identity import implementation_sources
from local_platform.integration.native_profile import IO_PROFILE, protocol
from local_platform.native.environment import allowed_environment
from local_platform.native.supervised_process import SupervisedProcess


def runtime_identity(key):
    locations = paths(key)
    result = subprocess.run([str(locations["python"]), "-I", "-c",
        "import importlib.metadata as m,json,sys; print(json.dumps({'python':sys.executable,"
        "'python_version':sys.version.split()[0],'versions':{d.metadata['Name'].lower():d.version for d in m.distributions()}}))"],
        capture_output=True, text=True, timeout=20, check=True, env=allowed_environment())
    identity = json.loads(result.stdout)
    if not {"numpy", "grpcio", "protobuf"}.issubset(identity["versions"]):
        raise ValueError("策略环境尚未完成 numpy / grpcio / protobuf 安装")
    identity.update(deployment="local_process",
                    code_sha256=digest({name: file_sha256(ROOT / name) for name in implementation_sources(key)}))
    return identity


class PretrainedControl:
    def __init__(self, models, compute_lock):
        self.models, self.compute_lock = models, compute_lock
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
        self.dispatch_pool = None
        self.processes = {}
        self._pending_execution_cleanup = {}

    def _owned(self, identifier):
        model = self.models.model(identifier)
        if not owns_model(model):
            raise HTTPException(409, "此模型不属于公开单臂检查点验证；请使用对应执行 profile 的验证入口")
        return model

    def catalog(self):
        registered = self.models.list()
        items = []
        for key, definition in MODELS.items():
            folder = paths(key)["checkpoint_dir"]
            row = {k: definition[k] for k in ("name", "repository", "access_note")}
            row.update(key=key, status="NOT_INSTALLED", installed_bytes=0, model_id=None, error=None)
            # Exclude duplicate hidden download caches; these bytes are not usable artifacts.
            if folder.is_dir():
                for path in folder.rglob("*"):
                    try:
                        if path.is_file() and not path.is_symlink() and not any(x.startswith(".") for x in path.relative_to(folder).parts):
                            row["installed_bytes"] += path.stat().st_size
                    except FileNotFoundError:
                        pass  # Atomic download promotion can race with a read-only status poll.
            if (folder / "installation.json").is_file():
                try:
                    installation, _ = validate_installation(folder, key)
                    row.update(status="INSTALLED", installed_bytes=sum(f["size_bytes"] for f in installation["files"]))
                except IncompleteInstallationError as exc:
                    row.update(status="NOT_INSTALLED", error=str(exc))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    row.update(status="REJECTED", error=str(exc))
            model = next((m for m in registered if m.get("algorithm") == key and owns_model(m)), None)
            if model and row["status"] != "REJECTED" and row["status"] != "NOT_INSTALLED":
                row.update(status=model["status"], model_id=model["id"], error=model.get("error"))
            elif model:
                row["model_id"] = model["id"]
                if model["status"] == "VALIDATING":
                    row.update(status="VALIDATING", error=model.get("error"))
                elif model["status"] == "READY":
                    row.update(status="REJECTED", error=row["error"] or "已验证模型文件缺失，请恢复完整安装后重新验证")
            items.append(row)
        return items

    def submit(self, key, *, _identifier=None, idempotency_key=None):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.submit(self, 'vla', algorithm=key, idempotency_key=idempotency_key)
        if key not in MODELS:
            raise HTTPException(404, "未知公开模型")
        if self.stop.is_set():
            raise HTTPException(409, "模型验证服务正在停止")
        with local_qualification_request(self.models, "vla", idempotency_key, key) as (previous, remember):
            if previous is not None:
                return previous
            for model in self.models.list():
                if model.get("algorithm") == key and owns_model(model) and model["status"] == "VALIDATING":
                    return remember(model)
            try:
                locations = paths(key)
                installation, weights = validate_installation(locations["checkpoint_dir"], key)
                verify_source(locations["source_path"], installation["source_revision"])
                runtime = runtime_identity(key)
                fixture = observation_fixture(ROOT)
                if not fixture.is_file():
                    raise ValueError("真实 LIBERO 输入样本尚未生成")
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                raise HTTPException(409, "模型安装尚未完成：" + str(exc)[-1500:]) from exc
            identifier = _identifier or uuid.uuid4().hex[:16]
            if len(identifier) != 16 or any(c not in '0123456789abcdef' for c in identifier):
                raise ValueError('Qualification model identifier must be 16 hexadecimal characters')
            folder = self.models.directory / "models" / identifier
            folder.mkdir(parents=True)
            manifest = {"id": identifier, "name": MODELS[key]["name"], "created_at": now(), "algorithm": key,
                "model_kind": "vision_language_action", "io_profile_id": IO_PROFILE, "execution_profile": IO_PROFILE,
                "task_id": "LIBERO-10", "benchmark_id": "libero",
                "weights_sha256": weights, "installation_sha256": digest(installation), "runtime": runtime,
                "observation_fixture_sha256": file_sha256(fixture),
                "fixture_metadata_sha256": file_sha256(fixture.with_suffix(".json")),
                "source": {"repository": installation["repository"], "revision": installation["revision"],
                           "source_revision": installation["source_revision"]},
                "training": dict(PUBLIC_PRETRAINED)}
            atomic_json(folder / "manifest.json", manifest)
            model = dict(manifest, status="VALIDATING", manifest_sha256=digest(manifest), validation=None,
                         validation_stage="queued", error=None)
            self.models._save("models", remember(model))
            notify_submission(self.queue, identifier, self.compute_lock)
            return model

    def start(self):
        self.dispatch_pool = DispatchPool(self.queue, self.execute, self.compute_lock,
                                          self.stop, "vla-validation", business_lane="qualification-vla", resource_mode="gpu", workload="execution").start()
        self.thread = self.dispatch_pool.thread

    def _update(self, identifier, execution_lease=None, **changes):
        with self.models.lock:
            if execution_lease is not None:
                execution_lease.assert_current()
            model = self._owned(identifier)
            if model["status"] == "VALIDATING":
                model.update(changes)
                self.models._save("models", model)
            return model

    def cancel(self, identifier):
        model = self._update(identifier, status="REJECTED", error="用户已取消模型验证", validation_stage="cancelled")
        with self.models.lock:
            process = self.processes.get(identifier)
        if process:
            self.models.terminate(process)
        return model

    def close(self):
        self.stop.set()
        with self.models.lock:
            identifiers = [m["id"] for m in self.models.list()
                           if owns_model(m) and m["status"] == "VALIDATING"]
        errors = []
        from local_platform.persistence.business_queue import detaching
        for identifier in ([] if detaching(self.compute_lock) else identifiers):
            try:
                self.cancel(identifier)
            except Exception as exc:
                errors.append(exc)
        if self.dispatch_pool is not None:
            self.dispatch_pool.close(timeout=10)
        with self.models.lock:
            pending = list(self._pending_execution_cleanup.items())
        for identifier, (process, lease, outcome) in pending:
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)
        if self.processes or self._pending_execution_cleanup or (self.thread and self.thread.is_alive()):
            raise errors[-1] if errors else RuntimeError("模型验证子进程尚未完成回收")

    def execute(self, identifier):
        cluster = getattr(self.compute_lock, 'cluster_execution', None)
        if cluster is not None:
            return cluster.model_qualifications.execute(self, identifier, 'vla')
        model = self._owned(identifier)
        if model["status"] != "VALIDATING":
            return
        cancelled = lambda: self.stop.is_set() or self._owned(identifier)["status"] != "VALIDATING"
        try:
            from local_platform.vla.resources import minimum_model_vram
            lease = self.compute_lock.claim("model_validation", identifier, mode="gpu", cancel=cancelled, workload="execution",
                                            minimum_gpu_memory_mib=minimum_model_vram(model))
        except Exception as exc:
            self._update(identifier, status="REJECTED", validation_stage="failed", error=str(exc))
            raise
        if lease is None:
            return
        process = None
        outcome = "failed"
        try:
            lease.assert_current()
            key, folder = model["algorithm"], self.models.directory / "models" / identifier
            if runtime_identity(key) != model["runtime"]:
                raise RuntimeError("验证排队期间运行环境已改变，请重新验证")
            config = {"vla_key": key, "manifest_path": str(folder / "manifest.json")}
            atomic_json(folder / "validation-config.json", config)
            with (folder / "validation.log").open("w") as log:
                with self.models.lock:
                    if cancelled():
                        outcome = "cancelled"
                        return
                    lease.assert_current()
                    process = SupervisedProcess([model["runtime"]["python"], "-u", "-m", "local_platform.vla.validate",
                        "--config", str(folder / "validation-config.json"), "--output", str(folder / "validation.json")],
                        receipt_path=folder / ("cleanup-" + uuid.uuid4().hex + ".json"), discard_receipt=True,
                        started=lambda child: self.processes.__setitem__(identifier, child),
                        cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                        pass_fds=_execution_pass_fds(self.compute_lock, lease),
                        env=lease.child_environment({**allowed_environment(), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "XLA_PYTHON_CLIENT_PREALLOCATE": "false"}))
                    self.processes[identifier] = process
                    self._update(identifier, execution_lease=lease, validation_stage="checkpoint_forward")
                deadline = time.monotonic() + 1800
                while process.poll() is None:
                    if cancelled():
                        outcome = "cancelled"
                        return
                    if time.monotonic() > deadline:
                        raise RuntimeError("模型验证超过 30 分钟墙钟预算")
                    time.sleep(.2)
                process.wait(timeout=10)
                if process.returncode:
                    raise RuntimeError("真实模型加载或前向验证失败：" + (folder / "validation.log").read_text(errors="replace")[-2000:])
                report = bounded_json(folder / "validation.json")
                if (report.get("valid") is not True or report.get("model_kind") != "vision_language_action"
                        or any(report.get(k) != model[k] for k in ("manifest_sha256", "weights_sha256", "observation_fixture_sha256", "fixture_metadata_sha256"))
                        or not 1 <= report.get("execution_horizon", 0) <= report.get("prediction_horizon", 0) <= 100):
                    raise RuntimeError("前向验证报告与冻结模型身份不一致")
                if runtime_identity(key) != model["runtime"]:
                    raise RuntimeError("模型验证期间运行环境已改变")
                result = self._update(identifier, execution_lease=lease, status="READY", validation=report, validation_stage="complete")
                outcome = "completed" if result["status"] == "READY" else "cancelled"
        except Exception as exc:
            self._update(identifier, execution_lease=lease, status="REJECTED", error=str(exc)[-3000:], validation_stage="failed")
            raise
        finally:
            if process is None:
                with self.models.lock:
                    process = self.processes.get(identifier)
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)


def evaluation_protocol(model, task_id=None, init_state_index=0, episodes=1):
    from local_platform.integration.execution_profiles import native_execution_requirement
    if reason := native_execution_requirement(model):
        raise ValueError(reason)
    if model.get("model_kind") != "vision_language_action" or model.get("algorithm") not in MODELS:
        raise ValueError("仅支持已注册的三个 VLA 算法")
    from local_platform.runners.libero_catalog import TASK_IDS
    return protocol(task_id or TASK_IDS[0], init_state_index, episodes)
