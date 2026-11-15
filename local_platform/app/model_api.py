"""Existing pretrained model and retired training HTTP routes."""
from __future__ import annotations

from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse
from local_platform.runs.media_api import artifact_path
from local_platform.native.serde import bounded_json, digest


def mount_model_api(app, manager, robotwin_models, robocasa_models):
    @app.get("/api/models")
    def models():
        from local_platform.vla.catalog import MODELS
        return {"items": [model for model in manager.models.list()
                          if model.get("model_kind") in {"vision_language_action", "external_policy_v2"}
                          and model.get("algorithm") in MODELS], "protocols": []}


    @app.post("/api/models", status_code=201, deprecated=True)
    def register_model():
        raise HTTPException(410, "倒立摆测试模型导入已移除；请使用已支持的机器人模型适配器")


    @app.get("/api/models/pretrained")
    def pretrained_models():
        from local_platform.vla.installation_catalog import catalog
        return {"items": catalog(manager.models.pretrained)}


    @app.post("/api/models/pretrained/{key}/validate", status_code=202)
    def validate_pretrained_model(key: str):
        return manager.models.pretrained.submit(key)


    @app.post("/api/models/{model_id}/cancel-validation")
    def cancel_model_validation(model_id: str):
        if robotwin_models.owns(manager.models.model(model_id)):
            return robotwin_models.cancel(model_id)
        if robocasa_models.owns(manager.models.model(model_id)):
            return robocasa_models.cancel(model_id)
        return manager.models.pretrained.cancel(model_id)


    @app.get("/api/models/{model_id}")
    def model(model_id: str):
        return manager.models.model(model_id)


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
            path = artifact_path(folder, name)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise HTTPException(409, "模型产物缺失或超出大小限制")
        if name == "manifest.json" and digest(bounded_json(path)) != registered["manifest_sha256"]:
            raise HTTPException(409, "模型清单与注册摘要不一致")
        return FileResponse(path, media_type="application/json",
                            filename=f"{model_id}-{name}")


    @app.get("/api/training/jobs")
    def training_jobs():
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")


    @app.post("/api/training/jobs", status_code=202, deprecated=True)
    def train():
        raise HTTPException(410, "前期倒立摆 CEM 训练入口已移除")


    @app.get("/api/training/jobs/{job_id}")
    def training_job(job_id: str):
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")


    @app.post("/api/training/jobs/{job_id}/cancel")
    def cancel_training(job_id: str):
        raise HTTPException(410, "旧训练入口已移除；训练接入属于下一阶段")
