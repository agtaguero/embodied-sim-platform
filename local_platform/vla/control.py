"""Supervised registration for the three fixed public checkpoints, without ML imports."""
import json
import logging
import os
import queue
import subprocess
import threading
import time
import uuid

from fastapi import HTTPException

from local_platform.model_control import (
    _claim_execution_lease, _execution_pass_fds, _reap_execution, atomic_json, bounded_json, digest, now,
)
from .artifacts import IncompleteInstallationError, validate_installation, verify_source, file_sha256
from .catalog import MODELS, ROOT, paths
from .profile import IO_PROFILE, protocol


def owns_model(model):
    """Keep the original single-arm checkpoints separate from other profiles."""
    return (model.get("algorithm") in MODELS and model.get("model_kind") == "vision_language_action"
            and model.get("execution_profile") in (None, IO_PROFILE)
            and model.get("io_profile_id") in (None, IO_PROFILE)
            and model.get("benchmark_id") in (None, "libero"))


def runtime_identity(key):
    locations = paths(key)
    result = subprocess.run([str(locations["python"]), "-I", "-c",
        "import importlib.metadata as m,json,sys; print(json.dumps({'python':sys.executable,"
        "'python_version':sys.version.split()[0],'versions':{d.metadata['Name'].lower():d.version for d in m.distributions()}}))"],
        capture_output=True, text=True, timeout=20, check=True)
    identity = json.loads(result.stdout)
    if not {"numpy", "grpcio", "protobuf"}.issubset(identity["versions"]):
        raise ValueError("策略环境尚未完成 numpy / grpcio / protobuf 安装")
    files = [ROOT / "local_platform" / name for name in (
        "policy_runtime.py", "policy_client.py", "rpc/policy_pb2.py", "rpc/policy_pb2_grpc.py",
        "rpc/policy_v2_pb2.py", "rpc/policy_v2_pb2_grpc.py",
        "vla/policy.py", "vla/checkpoint_bridge.py", "vla/artifacts.py", "vla/profile.py", "vla/catalog.py", "vla/validate.py",
        "vla/" + MODELS[key]["module"] + ".py")]
    files.extend(sorted((ROOT / "local_platform/integration").rglob("*.py")))
    files.append(ROOT / "contracts/policy_v2.proto")
    spec_dir = ROOT / "config/runtime-specs" / MODELS[key]["runtime"]
    files.extend(path for path in (spec_dir / "source.json", spec_dir / "checkpoint.json",
                                  spec_dir / "upstream-model-metadata.json") if path.is_file())
    identity.update(deployment="local_process", code_sha256=digest({str(p.relative_to(ROOT)): file_sha256(p) for p in files}))
    return identity


class PretrainedControl:
    def __init__(self, models, compute_lock):
        self.models, self.compute_lock = models, compute_lock
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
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
            row.update(key=key, status="NOT_INSTALLED", installed_bytes=0, model_id=None, error=None,
                       installation_status="NOT_INSTALLED", installation_error=None,
                       validation_stage=None, validation_created_at=None, validated_installation_matches=None)
            installation_identity = weights = None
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
                    installation, weights = validate_installation(folder, key)
                    installation_identity = digest(installation)
                    row.update(status="INSTALLED", installation_status="INSTALLED",
                               installed_bytes=sum(f["size_bytes"] for f in installation["files"]))
                except IncompleteInstallationError as exc:
                    row.update(status="NOT_INSTALLED", error=str(exc), installation_error=str(exc))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    row.update(status="REJECTED", installation_status="INVALID",
                               error=str(exc), installation_error=str(exc))
            model = next((m for m in registered if m.get("algorithm") == key and owns_model(m)), None)
            if model:
                row.update(model_id=model["id"], validation_stage=model.get("validation_stage"),
                           validation_created_at=model.get("created_at"))
                if installation_identity is not None:
                    # This cheap projection only compares already validated manifest
                    # identities. It never probes runtimes or rehashes model weights.
                    matches = (model.get("installation_sha256") == installation_identity
                               and model.get("weights_sha256") == weights)
                    row["validated_installation_matches"] = matches
                    if matches:
                        row.update(status=model["status"], error=model.get("error"))
                    elif model["status"] == "VALIDATING":
                        row.update(status="VALIDATING", error="当前安装与正在验证的冻结身份不同；请停止旧验证后重新验证")
                    else:
                        row.update(status="INSTALLED", error="当前安装与最近一次验证身份不一致，请重新验证")
                elif model["status"] == "VALIDATING":
                    row.update(status="VALIDATING", error=row["installation_error"]
                               or "当前安装不完整；正在进行的验证不代表当前安装可用")
                elif model["status"] == "READY":
                    row.update(status="REJECTED", error=row["error"] or "已验证模型文件缺失，请恢复完整安装后重新验证")
            items.append(row)
        return items

    def submit(self, key):
        if key not in MODELS:
            raise HTTPException(404, "未知公开模型")
        if self.stop.is_set():
            raise HTTPException(409, "模型验证服务正在停止")
        with self.models.lock:
            for model in self.models.list():
                if model.get("algorithm") == key and owns_model(model) and model["status"] == "VALIDATING":
                    return model
            try:
                locations = paths(key)
                installation, weights = validate_installation(locations["checkpoint_dir"], key)
                verify_source(locations["source_path"], installation["source_revision"])
                runtime = runtime_identity(key)
                fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
                if not fixture.is_file():
                    raise ValueError("真实 LIBERO 输入样本尚未生成")
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                raise HTTPException(409, "模型安装尚未完成：" + str(exc)[-1500:]) from exc
            identifier = uuid.uuid4().hex[:16]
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
                "training": {"source": "official_public_pretrained", "local_finetuning": False}}
            atomic_json(folder / "manifest.json", manifest)
            model = dict(manifest, status="VALIDATING", manifest_sha256=digest(manifest), validation=None,
                         validation_stage="queued", error=None)
            self.models._save("models", model)
            self.queue.put(identifier)
            return model

    def start(self):
        self.thread = threading.Thread(target=self.dispatch, daemon=True, name="vla-validation")
        self.thread.start()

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
        for identifier in identifiers:
            try:
                self.cancel(identifier)
            except Exception as exc:
                errors.append(exc)
        self.queue.put(None)
        if self.thread:
            self.thread.join(timeout=10)
        with self.models.lock:
            pending = list(self._pending_execution_cleanup.items())
        for identifier, (process, lease, outcome) in pending:
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)
        if self.processes or self._pending_execution_cleanup or (self.thread and self.thread.is_alive()):
            raise errors[-1] if errors else RuntimeError("模型验证子进程尚未完成回收")

    def dispatch(self):
        while not self.stop.is_set():
            identifier = self.queue.get()
            if identifier is None:
                return
            try:
                self.execute(identifier)
            except Exception:
                # Failure publication belongs to execute's current lease. Never
                # let a delayed dispatcher overwrite the successor's state.
                logging.getLogger(__name__).exception("Model validation failed: %s", identifier)

    def execute(self, identifier):
        model = self._owned(identifier)
        if model["status"] != "VALIDATING":
            return
        cancelled = lambda: self.stop.is_set() or self._owned(identifier)["status"] != "VALIDATING"
        lease = _claim_execution_lease(self.compute_lock, "model_validation", identifier, cancelled)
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
                    process = subprocess.Popen([model["runtime"]["python"], "-u", "-m", "local_platform.vla.validate",
                        "--config", str(folder / "validation-config.json"), "--output", str(folder / "validation.json")],
                        cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                        pass_fds=_execution_pass_fds(self.compute_lock, lease),
                        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "XLA_PYTHON_CLIENT_PREALLOCATE": "false"})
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
            _reap_execution(self.models, self.processes, self._pending_execution_cleanup,
                            identifier, process, lease, outcome)


def evaluation_protocol(model, task_id=None, init_state_index=0, episodes=1):
    from ..model_profiles import native_execution_requirement
    if reason := native_execution_requirement(model):
        raise ValueError(reason)
    if model.get("model_kind") != "vision_language_action" or model.get("algorithm") not in MODELS:
        raise ValueError("仅支持已注册的三个 VLA 算法")
    from local_platform.runners.libero import TASK_IDS
    return protocol(task_id or TASK_IDS[0], init_state_index, episodes)
