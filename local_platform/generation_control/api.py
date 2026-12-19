"""HTTP resources for generation; simulator packages stay out of this module."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile

from fastapi import Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from local_platform.data_assets.dataset import MAX_BYTES
from local_platform.persistence.business_queue import with_dispatch_receipt
from local_platform.generation.contracts import GenerationRequest, GenerationSubmit
from local_platform.generation.exports import ExportRequest
from local_platform.generation_control.dataset_lifecycle import DatasetDeleteRequest, DatasetPinRequest, RetentionRequest

UPLOAD_WRITE_BYTES = 4 * 1024**2


def mount_generation_api(app, service):
    def receipt(job):
        return with_dispatch_receipt(job, getattr(getattr(service, "manager", None), "compute_lock", None), "generation")

    @app.get("/api/generation-recipes")
    def recipes(background: bool = False, refresh: bool = False, known_revision: str | None = None):
        if background:
            return service.catalog_snapshot(refresh=refresh, known_revision=known_revision)
        return service.catalog()

    @app.post("/api/generation-plans", status_code=201)
    def create_plan(spec: GenerationRequest, idempotency_key: str | None = Header(default=None),
                    prefer: str | None = Header(default=None)):
        if service.plan_checks is not None:
            result = service.plan_checks.submit(spec.model_dump(), idempotency_key)
            if result.get("kind") == "generation_plan_check":
                if "respond-async" in {p.strip().lower() for p in (prefer or "").split(",")}:
                    return JSONResponse(result, status_code=202, headers={"Preference-Applied": "respond-async",
                                        "Location": "/api/generation-plan-checks/" + result["id"]})
                return service.plan_checks.wait_for_plan(result["id"])
            return result
        return service.create_plan(spec.model_dump(), idempotency_key)

    @app.get("/api/generation-plan-checks/{identifier}")
    def plan_check(identifier: str):
        if service.plan_checks is None:
            raise HTTPException(404, "生成计划校验不存在")
        return service.plan_checks.get(identifier)

    @app.get("/api/generation-plan-checks")
    def recent_plan_checks(recipe_id: str):
        return {"items": service.plan_checks.recent(recipe_id) if service.plan_checks is not None else []}

    @app.get("/api/generation-plans/{plan_id}")
    def plan(plan_id: str):
        return service.plan(plan_id)

    @app.delete("/api/generation-plans/{plan_id}")
    def archive_plan(plan_id: str):
        return service.archive_plan(plan_id)

    @app.post("/api/generations", status_code=202)
    def create_generation(spec: GenerationSubmit, idempotency_key: str | None = Header(default=None)):
        return receipt(service.submit(spec.plan_id, idempotency_key))

    @app.get("/api/generations")
    def generations():
        return service.list_jobs()

    @app.get("/api/generations/{job_id}")
    def generation(job_id: str):
        job = service.job(job_id)
        if service.validation_requests is not None and job.get("purpose") == "NATIVE_VALIDATION":
            job = {**job, "validation_registration": service.validation_requests.current(job_id)}
        return receipt(job)

    @app.post("/api/generations/{job_id}/cancel")
    def cancel_generation(job_id: str):
        return service.cancel(job_id)

    @app.post("/api/generations/{job_id}/validation", status_code=201)
    def finalize_native_validation(job_id: str, prefer: str | None = Header(default=None),
                                   idempotency_key: str | None = Header(default=None)):
        if service.validation_requests is not None:
            request = service.validation_requests.submit(job_id, idempotency_key)
            headers = {"Location": "/api/generations/" + job_id}
            if "respond-async" in {p.strip().lower() for p in (prefer or "").split(",")}:
                headers["Preference-Applied"] = "respond-async"
            return JSONResponse(request, status_code=202 if request["status"] in {"QUEUED", "ACTIVE"} else 200,
                                headers=headers)
        return service.finalize_native_validation(job_id)

    @app.post("/api/generations/{job_id}/validation/{identifier}/cancel")
    def cancel_registration(job_id: str, identifier: str):
        if service.validation_requests is None:
            raise HTTPException(404, "导出登记不存在")
        return service.validation_requests.cancel(job_id, identifier)

    @app.post("/api/generations/{job_id}/retry", status_code=202)
    def retry_generation(job_id: str, idempotency_key: str | None = Header(default=None)):
        return service.retry(job_id, idempotency_key)

    @app.get("/api/generations/{job_id}/logs")
    def logs(job_id: str, cursor: int = Query(default=0, ge=0),
             tail: int | None = Query(default=None, ge=1, le=2000)):
        """Read forward after cursor, optionally keeping only the newest matching lines."""
        return service.logs(job_id, cursor, tail=tail)

    @app.get("/api/datasets")
    def datasets():
        return service.list_dataset_views()

    @app.get("/api/generation-source-datasets")
    def generation_sources(task_id: str = Query(min_length=1), page: int = Query(1, ge=1),
                           page_size: int = Query(100, ge=1, le=100)):
        return service.source_datasets(task_id, page, page_size)

    @app.post("/api/datasets/import", status_code=201)
    async def import_dataset(request: Request):
        content_type = request.headers.get("content-type", "").split(";", 1)[0]
        if content_type not in {"application/zip", "application/octet-stream"}:
            raise HTTPException(415, "请上传 application/zip 原始数据集文件")
        length = request.headers.get("content-length")
        if length is not None:
            try:
                length_bytes = int(length)
            except ValueError as exc:
                raise HTTPException(400, "Content-Length 必须是非负整数") from exc
            if length_bytes < 0:
                raise HTTPException(400, "Content-Length 必须是非负整数")
            if length_bytes > MAX_BYTES:
                raise HTTPException(413, "导入文件上限为 512 MiB")
        uploads = service.root / "uploads"
        uploads.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=uploads, suffix=".zip", delete=False) as stream:
            path, total = Path(stream.name), 0
            try:
                # Disk writes happen in a worker thread, batched so the event loop never blocks on I/O.
                pending = bytearray()
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise HTTPException(413, "导入文件上限为 512 MiB")
                    pending.extend(chunk)
                    if len(pending) >= UPLOAD_WRITE_BYTES:
                        await asyncio.to_thread(stream.write, bytes(pending))
                        pending.clear()
                await asyncio.to_thread(lambda: (stream.write(pending), stream.flush()))
                try:
                    if request.headers.get("prefer", "").lower() == "respond-async" and service.import_requests is not None:
                        receipt = await asyncio.to_thread(service.import_requests.submit, path, request.headers.get("idempotency-key"))
                        return JSONResponse(receipt, status_code=200 if receipt["status"] in {"READY","FAILED"} else 202,
                                            headers={"Location": receipt["status_url"]})
                    return await asyncio.to_thread(service.import_archive, path, request.headers.get("idempotency-key"))
                except (ValueError, KeyError, OSError) as exc:
                    raise HTTPException(422, str(exc)) from exc
            finally:
                path.unlink(missing_ok=True)

    @app.get("/api/dataset-imports/{request_id}")
    def dataset_import_status(request_id: str):
        if service.import_requests is None:
            raise HTTPException(404, "此部署使用同步导入")
        return service.import_requests.get(request_id)

    @app.get("/api/datasets/{dataset_id}")
    def dataset(dataset_id: str):
        return service.dataset_view(dataset_id)

    @app.post("/api/dataset-retention/preview")
    def retention_preview(spec: RetentionRequest):
        return service.retention_preview(spec.model_dump())

    @app.get("/api/datasets/{dataset_id}/deletion-preview")
    def deletion_preview(dataset_id: str):
        return service.dataset_deletion_preview(dataset_id)

    @app.put("/api/datasets/{dataset_id}/pin")
    def pin_dataset(dataset_id: str, spec: DatasetPinRequest):
        return service.pin_dataset(dataset_id, spec.pinned)

    @app.delete("/api/datasets/{dataset_id}")
    def delete_dataset(dataset_id: str, spec: DatasetDeleteRequest):
        return service.delete_dataset(dataset_id, spec.model_dump())

    def export_unavailable():
        cluster = getattr(service.manager, "cluster_execution", None)
        if cluster is not None:
            try:
                cluster.profile_for("cli.dataset_export", route="dataset_export")
            except ValueError:
                return "当前集群没有可用的数据导出配置。请先启用专用导出镜像并核对任务路由。"
        return None

    @app.get("/api/datasets/{dataset_id}/export-options")
    def export_options(dataset_id: str):
        options = service.dataset_export_options(dataset_id)
        if reason := export_unavailable():
            return {**options, "unavailable_reason": reason, "hdf5_available": False,
                    "lerobot_v3": {**options["lerobot_v3"], "available": False, "reason": reason}}
        return options

    @app.post("/api/datasets/{dataset_id}/exports", status_code=201)
    def training_export(dataset_id: str, spec: ExportRequest):
        # Resolve the route again before acquiring a dataset lease and hydrating the entire tree.
        # The display probe can be stale or busy, and only describes the LeRobot reader.
        if reason := export_unavailable():
            raise HTTPException(409, reason)
        return service.export_training_dataset(dataset_id, spec.model_dump())

    @app.get("/api/dataset-exports/{export_id}")
    def download_training_export(export_id: str):
        path, metadata = service.training_export(export_id)
        extension = ".zip" if metadata["format"] == "lerobot_v3" else ".hdf5"
        return FileResponse(path, media_type="application/zip" if extension == ".zip" else "application/x-hdf5",
                            filename=metadata["dataset_id"] + "." + metadata["format"] + extension)

    @app.get("/api/datasets/{dataset_id}/download")
    def download(dataset_id: str):
        from local_platform.data_assets.rollout_api import LeasedStreamingResponse
        from local_platform.downloads import attachment

        result = service.download(dataset_id, streaming=True)
        if isinstance(result, tuple):
            stream, row = result
            return LeasedStreamingResponse(stream, media_type="application/zip", headers={
                "Content-Length": str(row["size_bytes"]), "ETag": '"' + row["sha256"] + '"',
                "Content-Disposition": attachment(dataset_id + ".zip")})
        return FileResponse(result, media_type="application/zip", filename=dataset_id + ".zip")
