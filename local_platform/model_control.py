"""Registry and frozen execution bindings for supported local VLA checkpoints.

Model loading and forward validation remain in isolated policy processes.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import threading
from datetime import datetime, timezone

from fastapi import HTTPException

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


def atomic_private_json(path, value):
    """Atomically write owner-only (0600) JSON, e.g. a policy bearer token."""
    path = Path(path)
    payload = canonical(value)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def bounded_json(path, maximum=1024 * 1024):
    with path.open("rb") as stream:
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError("JSON artifact exceeds its size budget")
    return json.loads(value)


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
        self.db.execute("CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        self.db.commit()
        from .vla.control import PretrainedControl
        self.compute_lock = compute_lock if compute_lock is not None else threading.Lock()
        self.pretrained = PretrainedControl(self, self.compute_lock)
        self.robotwin_registry = None
        self.robocasa_registry = None

    def _save(self, table, item):
        assert table == "models"
        with self.lock, self.db:
            self.db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?)", (item["id"], canonical(item)))
        return item

    def _get(self, table, identifier):
        assert table == "models"
        with self.lock:
            row = self.db.execute(f"SELECT payload FROM {table} WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "模型不存在")
        return json.loads(row[0])

    def list(self, table="models"):
        assert table == "models"
        with self.lock:
            rows = self.db.execute(f"SELECT payload FROM {table} ORDER BY rowid DESC LIMIT 200").fetchall()
        values = [json.loads(row[0]) for row in rows]
        return [self._model_view(value) for value in values]

    def _model_view(self, model):
        for registry in (self.robotwin_registry, self.robocasa_registry):
            if registry is not None and registry.owns(model):
                return registry.model(model["id"])
        return model

    def model(self, identifier):
        return self._model_view(self._get("models", identifier))

    def pretrained_binding(self, identifier, *, verify_weights=False):
        """Current local checkpoint admission, independent of a rollout protocol."""
        model = self.model(identifier)
        from .model_profiles import native_execution_requirement
        if reason := native_execution_requirement(model):
            raise HTTPException(409, reason)
        from .vla.catalog import MODELS
        if model.get("model_kind") != "vision_language_action" or model.get("algorithm") not in MODELS:
            raise HTTPException(409, "仅支持已注册的三个 VLA 算法")
        if model["status"] != "READY":
            raise HTTPException(409, "仅 READY 模型可创建评测")
        folder = self.directory / "models" / identifier
        manifest = bounded_json(folder / "manifest.json", 65536)
        if digest(manifest) != model["manifest_sha256"]:
            raise HTTPException(409, "已注册模型 manifest 被更改，请重新注册")
        from .vla.control import runtime_identity
        try:
            runtime = runtime_identity(model["algorithm"])
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, str(exc)) from exc
        if runtime != manifest.get("runtime"):
            raise HTTPException(409, "模型验证后代码或运行环境已改变，请重新验证")
        from .vla.artifacts import validate_installation
        from .vla.catalog import paths
        try:
            installed, weights = validate_installation(paths(model["algorithm"])["checkpoint_dir"], model["algorithm"],
                                                       verify_bytes=verify_weights)
            if weights != manifest["weights_sha256"] or digest(installed) != manifest["installation_sha256"]:
                raise ValueError("模型安装清单与注册身份不一致")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "模型文件缺失或已改变，请重新验证：" + str(exc)) from exc
        return {"model_id": identifier, "model_manifest_sha256": model["manifest_sha256"],
                "weights_sha256": model["weights_sha256"], "runtime": runtime}

    def evaluation_binding(self, identifier, task_id=None, init_state_index=0, episodes=1):
        binding = self.pretrained_binding(identifier)
        from .vla.control import evaluation_protocol
        try:
            protocol = evaluation_protocol(self.model(identifier), task_id, init_state_index, episodes)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {**binding, "protocol": protocol, "protocol_sha256": digest(protocol)}

    def policy_config(self, run):
        fixed = run["execution_binding"]["policy"]
        if "protocol_execution" in fixed.get("protocol", {}):
            raise RuntimeError("旧 LIBERO 案例策略配置已退役，请使用原生评测创建新任务")
        model = self.model(fixed["model_id"])
        from .model_profiles import native_execution_requirement
        if reason := native_execution_requirement(model):
            raise RuntimeError(reason)
        from .vla.control import runtime_identity
        from .vla.catalog import MODELS
        if model.get("model_kind") != "vision_language_action" or model.get("algorithm") not in MODELS:
            raise RuntimeError("仅支持已注册的三个 VLA 算法")
        runtime = runtime_identity(model["algorithm"])
        if runtime != fixed["runtime"]:
            raise RuntimeError("冻结策略运行时或代码已改变，请重新创建评测")
        if model["status"] != "READY" or model["manifest_sha256"] != fixed["model_manifest_sha256"]:
            raise RuntimeError("冻结模型身份不可用")
        folder = self.directory / "models" / model["id"]
        config = {"vla_key": model["algorithm"], "manifest_path": str(folder / "manifest.json"),
                "scope": {"project_id": "local-default", "run_id": run["id"], "attempt_id": "attempt-1",
                          "shard_id": "shard-0", "policy_epoch": run["_policy_epoch"]},
                "binding": {"model_id": model["id"], "model_manifest_sha256": model["manifest_sha256"],
                            "policy_runtime_release_id": "local-vla-policy.v1",
                            "policy_adapter_release_id": model["algorithm"],
                            "io_profile_id": fixed["protocol"]["io_profile_id"], "execution_profile_id": fixed["protocol"]["id"]},
                "token": secrets.token_urlsafe(32), "max_contexts": 1, "max_episode_commands": fixed["protocol"]["max_steps"],
                "max_prediction_compute_ms": 300000, "rpc_wait_timeout_ms": 5000,
                "recovery_deadline_ms": 600000, "startup_timeout_seconds": 1800}
        if fixed.get("integration_plan"):
            from .integration import verify_binding
            verify_binding(fixed["integration_plan"], require_current=True)
            config["integration_plan"] = fixed["integration_plan"]
            config["binding"]["policy_runtime_release_id"] = "local-vla-policy.v3"
        return config

    def start(self):
        from .robotwin_execution.model_registry import owns_model as robotwin_owned
        from .robocasa_execution.model_registry import owns_model as robocasa_owned
        for model in self.list():
            if model["status"] == "VALIDATING" and not robotwin_owned(model) and not robocasa_owned(model):
                model.update(status="REJECTED", error="服务重启时验证中断，请重新注册")
                self._save("models", model)
        self.pretrained.start()

    def close(self):
        self.pretrained.close()
