"""Registry and frozen execution bindings for supported local VLA checkpoints.

Model loading and forward validation remain in isolated policy processes.
"""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import subprocess
import threading
from time import monotonic

from fastapi import HTTPException
from local_platform.execution_errors import AttemptFenced, VersionReadUnavailable
from local_platform.persistence.domain import connect_domain, local_statement
from local_platform.native.serde import canonical, digest, bounded_json
from local_platform.read_cache import ReadCache, file_stamp


_INPUT_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def _checkpoint_inputs(key, verify_weights=False):
    from local_platform.vla import control as lifecycle
    from local_platform.vla.artifacts import validate_installation
    from local_platform.vla.catalog import paths

    runtime = lifecycle.runtime_identity(key)
    installed, weights = validate_installation(paths(key)["checkpoint_dir"], key, verify_bytes=verify_weights)
    return runtime, weights, digest(installed)


def _display_inputs(key):
    try:
        return _checkpoint_inputs(key), None
    except _INPUT_ERRORS as exc:
        return None, str(exc)


def _checkpoint_binding(directory, model, *, verify_weights=False, display_inputs=None, manifests=None):
    identifier, key = model["id"], model["algorithm"]
    try:
        path = directory / "models" / identifier / "manifest.json"
        def read_manifest():
            value = bounded_json(path, 65536)
            return value, digest(value)
        manifest, sha = (manifests.get((path, file_stamp(path)), read_manifest) if manifests is not None
                         else read_manifest())
        if not isinstance(manifest, dict) or sha != model.get("manifest_sha256"):
            raise ValueError("已注册模型 manifest 被更改，请重新注册")
        if display_inputs is None:
            runtime, weights, installation = _checkpoint_inputs(key, verify_weights)
        else:
            inputs, error = display_inputs.get((key, int(monotonic() // 30)), lambda: _display_inputs(key))
            if error is not None:
                raise ValueError(error)
            runtime, weights, installation = inputs
        if runtime != manifest.get("runtime"):
            raise ValueError("模型验证后代码或运行环境已改变，请重新验证")
        if weights != manifest["weights_sha256"] or installation != manifest["installation_sha256"]:
            raise ValueError("模型安装清单与注册身份不一致，请重新验证")
    except _INPUT_ERRORS as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"model_id": identifier, "model_manifest_sha256": model["manifest_sha256"],
            "weights_sha256": weights, "runtime": runtime}


class ModelControl:
    def __init__(self, directory: Path, terminate, compute_lock):
        self.directory, self.terminate = directory, terminate
        self.release_qualifications = None
        self.lock = threading.RLock()
        self.display_inputs = ReadCache(max_entries=8)
        self.display_manifests = ReadCache(max_entries=512)
        self.db = connect_domain(directory / "models.sqlite3", "models", rows=False)

        local_statement(self.db, "CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        local_statement(self.db, """CREATE TABLE IF NOT EXISTS qualification_requests (
            key_sha256 TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL,
            model_id TEXT NOT NULL REFERENCES models(id) DEFERRABLE INITIALLY DEFERRED,
            qualification_round INTEGER NOT NULL CHECK (qualification_round > 0))""")
        self.db.commit()
        from local_platform.vla.control import PretrainedControl
        self.compute_lock = compute_lock
        self.pretrained = PretrainedControl(self, self.compute_lock)
        # Fixed-family registries own their records' views and recovery.
        self.native_registries = ()

    def attach_native_registry(self, registry):
        if registry in self.native_registries:
            raise ValueError("Native model registry is already attached")
        self.native_registries += (registry,)

    def _save(self, table, item):
        assert table == "models"
        with self.lock, self.db:
            self.db.execute(f"INSERT INTO {table} VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload", (item["id"], canonical(item)))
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
        return self._current_views(json.loads(raw) for raw, in rows)

    def libero_checkpoints(self):
        from local_platform.vla.catalog import owns_model
        with self.lock:
            rows = self.db.execute("""SELECT payload FROM models
                WHERE json_extract(payload,'$.model_kind')='vision_language_action'
                AND COALESCE(json_extract(payload,'$.benchmark_id'),'libero')='libero'
                ORDER BY rowid DESC""").fetchall()
        models = (json.loads(raw) for raw, in rows)
        return self._current_views(model for model in models if owns_model(model))

    def _current_views(self, models):
        items = []
        for model in models:
            try:
                items.append(self.current_checkpoint_view(self._model_view(model)))
            except VersionReadUnavailable:
                items.append(dict(model, status="BLOCKED", model_ready=False, qualified_status=model["status"],
                                  error="暂时无法读取已登记的资格证明，请稍后重试"))
        return items

    def validating_models(self):
        with self.lock:
            rows = self.db.execute("""SELECT payload FROM models
                WHERE json_extract(payload,'$.status')='VALIDATING' ORDER BY rowid DESC""").fetchall()
        return [json.loads(raw) for raw, in rows]

    def latest_native_registration(self, algorithm, profile):
        with self.lock:
            row = self.db.execute("""SELECT id FROM models WHERE json_extract(payload,'$.algorithm')=?
                AND json_extract(payload,'$.execution_profile')=? ORDER BY rowid DESC LIMIT 1""",
                (algorithm, profile)).fetchone()
        return row[0] if row else None

    def native_registration_options(self, algorithm, profile):
        """Return the newest registration and possible fallback IDs for this family only."""
        with self.lock:
            latest = self.latest_native_registration(algorithm, profile)
            if not latest:
                return []
            ready = self.db.execute("""SELECT id, json_extract(payload,'$.cluster_profile_id') FROM models
                WHERE json_extract(payload,'$.algorithm')=? AND json_extract(payload,'$.execution_profile')=?
                AND json_extract(payload,'$.status')='READY' AND id<>? ORDER BY rowid DESC""",
                (algorithm, profile, latest)).fetchall()
        return [(latest, None), *ready]

    def qualification_candidates(self):
        """Find pending qualifications and retained registrations across all pages."""
        state, archive = "json_extract(payload,'$.status')", "json_extract(payload,'$.retained_model_artifact')"
        with self.lock:
            rows = self.db.execute(f"SELECT payload FROM models WHERE {state} IN ('VALIDATING','READY') OR {archive} IS NOT NULL").fetchall()
        return [json.loads(row[0]) for row in rows]

    def _model_view(self, model):
        for registry in self.native_registries:
            if registry.owns(model):
                return registry.model(model["id"])
        if self.release_qualifications:
            try:
                return self.release_qualifications.project_registered(model)
            except AttemptFenced as exc:
                return dict(model, status="BLOCKED", model_ready=False, qualified_status=model["status"], error=str(exc))
        return model

    def current_checkpoint_view(self, model):
        from local_platform.vla.catalog import owns_model
        if model["status"] != "READY" or not owns_model(model):
            return model
        cluster = getattr(self.compute_lock, "cluster_execution", None)
        if cluster is not None:
            from local_platform.cluster_execution.model_profile import registered_profile
            # Lists and details only need current metadata. Execution still verifies the proof.
            if (model.get("cluster_model_kind") != "vla" or not model.get("cluster_qualification_sha256")
                    or registered_profile(cluster.executor.configuration, model) is None):
                return dict(model, status="BLOCKED", qualified_status="READY", model_ready=False,
                            error="此模型尚无匹配当前集群配置和镜像的资格记录，请在目标集群重新验证。")
            return model
        try:
            _checkpoint_binding(self.directory, model, display_inputs=self.display_inputs, manifests=self.display_manifests)
        except HTTPException as exc:
            return dict(model, status="BLOCKED", qualified_status="READY", model_ready=False, error=exc.detail)
        return model

    def model(self, identifier):
        return self._model_view(self._get("models", identifier))

    def pretrained_binding(self, identifier, *, verify_weights=False):
        """Current local checkpoint admission, independent of a rollout protocol."""
        model = self.model(identifier)
        from local_platform.integration.execution_profiles import native_execution_requirement
        if reason := native_execution_requirement(model):
            raise HTTPException(409, reason)
        from local_platform.vla.catalog import MODELS
        if model.get("model_kind") != "vision_language_action" or model.get("algorithm") not in MODELS:
            raise HTTPException(409, "仅支持已注册的三个 VLA 算法")
        if model["status"] != "READY":
            raise HTTPException(409, "仅 READY 模型可创建评测")
        return _checkpoint_binding(self.directory, model, verify_weights=verify_weights)

    def evaluation_binding(self, identifier, task_id=None, init_state_index=0, episodes=1):
        binding = self.pretrained_binding(identifier)
        from local_platform.vla.control import evaluation_protocol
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
        from local_platform.integration.execution_profiles import native_execution_requirement
        if reason := native_execution_requirement(model):
            raise RuntimeError(reason)
        from local_platform.vla.control import runtime_identity
        from local_platform.vla.catalog import MODELS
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
            from local_platform.integration import verify_binding
            verify_binding(fixed["integration_plan"])
            config["integration_plan"] = fixed["integration_plan"]
            config["binding"]["policy_runtime_release_id"] = "local-vla-policy.v3"
        return config

    def start(self):
        from local_platform.persistence.business_queue import for_capacity
        durable = for_capacity(getattr(self.pretrained, "compute_lock", None))
        for model in self.validating_models():
            if not any(registry.owns(model) for registry in self.native_registries):
                if durable and model.get("cluster_model_kind") == "vla" and durable.restart_state("qualification-vla", model["id"]):
                    continue
                model.update(status="REJECTED", error="服务重启时验证中断，请重新注册")
                self._save("models", model)
        self.pretrained.start()

    def close(self):
        self.pretrained.close()
