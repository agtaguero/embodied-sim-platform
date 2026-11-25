"""Registry and frozen execution bindings for supported local VLA checkpoints.

Model loading and forward validation remain in isolated policy processes.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
import secrets
import subprocess
import threading

from fastapi import HTTPException
from local_platform.execution_errors import VersionReadUnavailable
from local_platform.persistence.domain import connect_domain, local_statement
from local_platform.native.serde import canonical, digest, bounded_json


class ModelControl:
    def __init__(self, directory: Path, terminate, compute_lock):
        self.directory, self.terminate = directory, terminate
        self.lock = threading.RLock()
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

    @contextmanager
    def local_qualification_request(self, family, key, parameters):
        """Bind a workstation submission to its registration in the same transaction."""
        if key is None:
            with self.lock:
                yield None, lambda model: model
            return
        key_sha = digest([family, key])
        request_sha = digest(["workstation", family, parameters])
        with self.lock, self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT request_sha256,model_id,qualification_round FROM qualification_requests "
                                  "WHERE key_sha256=?", (key_sha,)).fetchone()
            previous = None
            if row is not None:
                previous = self._get("models", row[1])
                if (row[0] != request_sha or row[2] != previous.get("qualification_round", 1)
                        or previous.get("cluster_model_kind")):
                    raise HTTPException(409, "资格请求的参数或执行配置已改变",
                                        headers={"Idempotency-Status": "terminal"})

            def remember(model):
                self.db.execute("INSERT INTO qualification_requests(key_sha256,request_sha256,model_id,qualification_round) "
                                "VALUES(?,?,?,?)", (key_sha, request_sha, model["id"], model.get("qualification_round", 1)))
                return model

            if previous is None:
                yield None, remember
                return
        # Native ready views check their current evidence without holding the receipt writer.
        yield self._model_view(previous), None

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
        items = []
        for row in rows:
            model = json.loads(row[0])
            try:
                items.append(self._model_view(model))
            except VersionReadUnavailable:
                items.append(dict(model, status="BLOCKED", model_ready=False, qualified_status=model["status"],
                                  error="暂时无法读取已登记的资格证明，请稍后重试"))
        return items

    def qualification_candidates(self):
        """Find pending qualifications and retained registrations across all pages."""
        import sqlite3

        if isinstance(self.db, sqlite3.Connection):
            state, archive = "json_extract(payload,'$.status')", "json_extract(payload,'$.retained_model_artifact')"
        else:
            state, archive = "payload::jsonb->>'status'", "payload::jsonb->>'retained_model_artifact'"
        with self.lock:
            rows = self.db.execute(f"SELECT payload FROM models WHERE {state}='VALIDATING' OR {archive} IS NOT NULL").fetchall()
        return [json.loads(row[0]) for row in rows]

    def _model_view(self, model):
        for registry in self.native_registries:
            if registry.owns(model):
                return registry.model(model["id"])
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
        folder = self.directory / "models" / identifier
        manifest = bounded_json(folder / "manifest.json", 65536)
        if digest(manifest) != model["manifest_sha256"]:
            raise HTTPException(409, "已注册模型 manifest 被更改，请重新注册")
        from local_platform.vla.control import runtime_identity
        try:
            runtime = runtime_identity(model["algorithm"])
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, str(exc)) from exc
        if runtime != manifest.get("runtime"):
            raise HTTPException(409, "模型验证后代码或运行环境已改变，请重新验证")
        from local_platform.vla.artifacts import validate_installation
        from local_platform.vla.catalog import paths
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
        for model in self.list():
            if model["status"] == "VALIDATING" and not any(registry.owns(model) for registry in self.native_registries):
                if durable and model.get("cluster_model_kind") == "vla" and durable.restart_state("qualification-vla", model["id"]):
                    continue
                model.update(status="REJECTED", error="服务重启时验证中断，请重新注册")
                self._save("models", model)
        self.pretrained.start()

    def close(self):
        self.pretrained.close()
