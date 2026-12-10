"""Current pretrained model and report HTTP routes."""
from __future__ import annotations

import json
from typing import Literal

from fastapi import Header, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from local_platform.runs.media_api import artifact_path
from local_platform.native.serde import digest
from local_platform.execution_errors import (AttemptFenced, QualificationProfileError, QualificationRegistrationConflict,
                                             ReplicaCacheStateError)
from local_platform.cluster_execution.artifact_store.domain_files import DomainFileTooLarge


class NativeModelValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)


def mount_model_api(app, manager, robotwin_models, robocasa_models):
    native_registries = {"robotwin": robotwin_models, "robocasa": robocasa_models}

    def submit_qualification(register, *args, idempotency_key, **parameters):
        try:
            return register(*args, idempotency_key=idempotency_key, **parameters)
        except QualificationRegistrationConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except AttemptFenced as exc:
            raise HTTPException(409, "资格请求与当前登记不一致，请核对资格证明") from exc
        except QualificationProfileError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/native-models/{benchmark}/validate", status_code=202)
    def validate_native_model(benchmark: Literal["robotwin", "robocasa"], spec: NativeModelValidation,
                              idempotency_key: str | None = Header(None, min_length=1, max_length=128)):
        """Real forward validation of the fixed RoboTwin/RoboCasa model family."""
        registry = native_registries[benchmark]
        return submit_qualification(registry.submit, name=spec.name, idempotency_key=idempotency_key)

    @app.get("/api/models")
    def models():
        from local_platform.vla.catalog import MODELS
        return {"items": [model for model in manager.models.list()
                          if model.get("model_kind") in {"vision_language_action", "external_policy_v2"}
                          and model.get("algorithm") in MODELS], "protocols": []}


    @app.get("/api/models/pretrained")
    def pretrained_models():
        return {"items": manager.models.pretrained.catalog()}


    @app.post("/api/models/pretrained/{key}/validate", status_code=202)
    def validate_pretrained_model(key: str, idempotency_key: str | None = Header(None, min_length=1, max_length=128)):
        return submit_qualification(manager.models.pretrained.submit, key, idempotency_key=idempotency_key)


    @app.post("/api/models/{model_id}/cancel-validation")
    def cancel_model_validation(model_id: str):
        if robotwin_models.owns(manager.models.model(model_id)):
            return robotwin_models.cancel(model_id)
        if robocasa_models.owns(manager.models.model(model_id)):
            return robocasa_models.cancel(model_id)
        return manager.models.pretrained.cancel(model_id)


    @app.get("/api/models/{model_id}")
    def model(model_id: str):
        return manager.models.current_checkpoint_view(manager.models.model(model_id))


    @app.get("/api/models/{model_id}/artifacts/{name}")
    def model_artifact(model_id: str, name: str):
        registered = manager.models.model(model_id)
        if registered["status"] != "READY" or name not in {"manifest.json", "validation.json"}:
            raise HTTPException(404, "已验证模型产物不存在")
        if registered.get("model_kind") == "external_policy_v2":
            payload = registered["descriptor"] if name == "manifest.json" else registered.get("validation")
            if name == "validation.json" and (not isinstance(payload, dict)
                    or payload.get("report_kind") != "protocol_io" or payload.get("passed") is not True):
                raise HTTPException(409, "当前外部模型缺少有效的协议 I/O 验证报告")
            return JSONResponse(payload, headers={"Content-Disposition": f'attachment; filename="{registered["id"]}-{name}"'})
        folder = manager.directory / "models" / model_id
        try:
            if folder.is_symlink() or folder.resolve().parent != (manager.directory / "models").resolve():
                raise ValueError("模型目录无效")
            cluster = getattr(manager, "cluster_execution", None)
            family = registered.get("cluster_model_kind") if cluster is not None else None
            if family is not None:
                proof, folder = cluster.model_qualifications.artifact_binding(registered)
                if name == "validation.json":
                    report = proof["model"].get("validation")
                    if not isinstance(report, dict) or not report or report != registered.get("validation"):
                        raise HTTPException(409, "验证报告与当前封存资格不一致")
                    response = JSONResponse(report, headers={"Content-Disposition":
                        f'attachment; filename="{model_id}-{name}"'})
                    if len(response.body) > 1024 * 1024:
                        raise HTTPException(409, "模型产物超出大小限制")
                    return response
            path = artifact_path(folder, name)
            files = getattr(manager, "domain_files", None)
            available = bool(files.hydrate(path, max_bytes=1024**2)) if files is not None else path.is_file()
            if not available and family in {"robotwin", "robocasa"} and name == "manifest.json":
                manifest = cluster.model_qualifications.retained_native_manifest(registered, proof)
                return Response(manifest, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{model_id}-{name}"'})
            if not available:
                raise HTTPException(409, "模型产物缺失")
        except AttemptFenced as exc:
            raise HTTPException(409, "模型资格与当前登记不一致") from exc
        except DomainFileTooLarge as exc:
            raise HTTPException(409, "模型产物缺失或超出大小限制") from exc
        except ReplicaCacheStateError as exc:
            raise HTTPException(503, "当前副本暂时无法读取模型产物", headers={"Retry-After": "2"}) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        try:
            if not path.is_file():
                raise ValueError("模型产物缺失")
            with path.open("rb") as stream:
                content = stream.read(1024**2 + 1)
            if len(content) > 1024**2:
                raise ValueError("模型产物超出大小限制")
            expected = registered.get("manifest_sha256") if name == "manifest.json" else digest(registered["validation"])
            record = json.loads(content)
            if not isinstance(record, dict) or digest(record) != expected:
                raise ValueError("模型产物与登记内容不一致")
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise HTTPException(409, "无法核对已登记的模型产物") from exc
        return Response(content, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{model_id}-{name}"'})
