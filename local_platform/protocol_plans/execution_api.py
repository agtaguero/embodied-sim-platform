from typing import Literal

from fastapi import APIRouter, Header, Query
from fastapi.responses import FileResponse, JSONResponse

from local_platform.protocol_plans.api import BoundedRoute


def mount_native_execution_api(app, service, *, namespace, create_schema, budget_schema):
    router = APIRouter(prefix=f"/api/{namespace}-executions", tags=[f"{namespace}-execution"], route_class=BoundedRoute)

    @router.get("/options")
    def options(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100), defer_models: bool = False):
        return service.options(offset=offset, limit=limit, defer_models=defer_models)

    @router.get("/model-options")
    def model_options():
        return service.model_options()

    @router.post("/preview")
    def preview(spec: create_schema):
        return service.preview(spec.model_dump())

    @router.post("", status_code=201)
    def create(spec: create_schema, idempotency_key: str | None = Header(default=None)):
        return service.create(spec.model_dump(), idempotency_key)

    @router.get("")
    def records(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        return service.list(offset=offset, limit=limit)

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return service.get(execution_id)

    @router.post("/{execution_id}/execute-pending")
    def execute_pending(execution_id: str, spec: budget_schema):
        return service.enqueue_pending(execution_id, spec.model_dump())

    @router.post("/{execution_id}/retry-failed")
    def retry_failed(execution_id: str, spec: budget_schema):
        return service.retry_failed(execution_id, spec.model_dump())

    @router.post("/{execution_id}/cancel")
    def cancel_all(execution_id: str):
        return service.cancel(execution_id)

    @router.post("/{execution_id}/streams/{stream_id}/execute")
    def execute(execution_id: str, stream_id: str, spec: budget_schema):
        return service.enqueue(execution_id, stream_id, spec.model_dump())

    @router.post("/{execution_id}/streams/{stream_id}/resume")
    def resume(execution_id: str, stream_id: str, spec: budget_schema):
        return service.enqueue(execution_id, stream_id, spec.model_dump(), resume=True)

    @router.post("/{execution_id}/streams/{stream_id}/cancel")
    def cancel(execution_id: str, stream_id: str):
        return service.cancel(execution_id, stream_id)

    @router.get("/{execution_id}/streams/{stream_id}/attempts")
    def attempts(execution_id: str, stream_id: str, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        return service.attempts(execution_id, stream_id, offset=offset, limit=limit)

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{run_id}")
    def attempt(execution_id: str, stream_id: str, run_id: str):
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
