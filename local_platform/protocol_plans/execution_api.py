from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.encoders import jsonable_encoder

from local_platform.protocol_plans.api import BoundedRoute


def mount_native_execution_api(app, service, *, namespace, create_schema, budget_schema, model_catalog=None):
    router = APIRouter(prefix=f"/api/{namespace}-executions", tags=[f"{namespace}-execution"], route_class=BoundedRoute)
    catalog_args = {"model_catalog": model_catalog} if model_catalog is not None else {}

    @router.get("/options")
    def options(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100), defer_models: bool = False):
        return service.options(offset=offset, limit=limit, defer_models=defer_models, **catalog_args)

    @router.get("/model-options")
    def model_options(warmup_model: str | None = None):
        if warmup_model is not None:
            return service.warmup_capability(warmup_model)
        return service.model_options(**catalog_args)

    def check_response(result):
        if result.get("kind") != "native_preflight_check":
            return result
        completed = result["status"] in {"SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED", "RECOVERY_REQUIRED"}
        return JSONResponse(jsonable_encoder(result), status_code=200 if completed else 202, headers={
            "Location": f"/api/{namespace}-executions/checks/{result['id']}",
            "Preference-Applied": "respond-async", "Cache-Control": "no-store"})

    @router.post("/preview")
    def preview(spec: create_schema, prefer: str = Header(default=""), idempotency_key: str | None = Header(default=None),
                release_check: UUID | None = None):
        if release_check is not None:
            return service.release_warmup_check(str(release_check), idempotency_key)
        if prefer.strip().lower() == "respond-async":
            return check_response(service.preview(spec.model_dump(), deferred=True, key=idempotency_key))
        return service.preview(spec.model_dump())

    @router.get("/checks/{identifier}")
    def read_check(identifier: UUID):
        check_id = str(identifier)
        return check_response(service.preview(service.check_request(check_id), deferred=True, check_id=check_id))

    @router.post("", status_code=201)
    def create(spec: create_schema, idempotency_key: str | None = Header(default=None), check_id: UUID | None = None):
        if check_id is not None:
            return service.create(spec.model_dump(), idempotency_key, check_id=str(check_id))
        return service.create(spec.model_dump(), idempotency_key)

    @router.get("")
    def records(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        return service.list(offset=offset, limit=limit)

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return service.get(execution_id)

    @router.post("/{execution_id}/execute-pending")
    def execute_pending(execution_id: str, spec: budget_schema):
        return service.enqueue_pending(execution_id, spec.model_dump(exclude_unset=True))

    @router.post("/{execution_id}/retry-failed")
    def retry_failed(execution_id: str, spec: budget_schema):
        return service.retry_failed(execution_id, spec.model_dump(exclude_unset=True))

    @router.post("/{execution_id}/cancel")
    def cancel_all(execution_id: str):
        return service.cancel(execution_id)

    @router.post("/{execution_id}/streams/{stream_id}/execute")
    def execute(execution_id: str, stream_id: str, spec: budget_schema,
                warmup: Literal["prepare", "submit"] | None = None, run_id: str | None = None,
                click_ms: float | None = Query(None, gt=0, le=1e14),
                selection_to_click_ms: float | None = Query(None, ge=0, le=1e11),
                clock_error_ms: float | None = Query(None, ge=0, le=86400000)):
        if warmup == "submit":
            if not run_id or spec.model_fields_set:
                raise HTTPException(422, "提交已预热任务需要原运行编号和冻结预算")
            timing = {"click_ms": click_ms, "selection_to_click_ms": selection_to_click_ms, "clock_error_ms": clock_error_ms}
            if all(v is None for v in timing.values()):
                timing = None
            elif any(v is None for v in timing.values()):
                raise HTTPException(422, "浏览器计时记录不完整")
            return service.warmup_status(execution_id, stream_id, run_id, submit=True, browser_timing=timing)
        if warmup == "prepare":
            return service.enqueue(execution_id, stream_id, spec.model_dump(exclude_unset=True), prepare=True)
        return service.enqueue(execution_id, stream_id, spec.model_dump(exclude_unset=True))

    @router.post("/{execution_id}/streams/{stream_id}/resume")
    def resume(execution_id: str, stream_id: str, spec: budget_schema):
        return service.enqueue(execution_id, stream_id, spec.model_dump(exclude_unset=True), resume=True)

    @router.post("/{execution_id}/streams/{stream_id}/cancel")
    def cancel(execution_id: str, stream_id: str, run_id: str | None = None):
        if run_id is not None:
            return service.cancel(execution_id, stream_id, run_id=run_id)
        return service.cancel(execution_id, stream_id)

    @router.get("/{execution_id}/streams/{stream_id}/attempts")
    def attempts(execution_id: str, stream_id: str, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        return service.attempts(execution_id, stream_id, offset=offset, limit=limit)

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{run_id}")
    def attempt(execution_id: str, stream_id: str, run_id: str, warmup: bool = False):
        if warmup:
            return JSONResponse(jsonable_encoder(service.warmup_status(execution_id, stream_id, run_id)),
                                headers={"Cache-Control": "no-store"})
        return service.attempt(execution_id, stream_id, run_id)

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{run_id}/logs")
    def logs(execution_id: str, stream_id: str, run_id: str, channel: Literal["native", "policy"] = "native"):
        return JSONResponse(service.log_tail(execution_id, stream_id, run_id, channel),
                            headers={"Cache-Control": "no-store"})

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{run_id}/cases/{case_id}/videos/{camera}")
    def video(execution_id: str, stream_id: str, run_id: str, case_id: str, camera: str):
        return FileResponse(service.video(execution_id, stream_id, run_id, case_id, camera), media_type="video/mp4")

    app.include_router(router)
    return router
