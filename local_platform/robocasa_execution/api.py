from fastapi import APIRouter, Header, Query
from fastapi.responses import Response

from ..protocol_plans.api import BoundedRoute
from .models import ExecutionCreate, ModelValidation, RunBudget


def mount_robocasa_execution_api(app, service):
    router = APIRouter(prefix="/api/robocasa-executions", tags=["robocasa-execution"], route_class=BoundedRoute)

    @router.get("/options")
    def options(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        return service.options(offset=offset, limit=limit)

    @router.post("/models/validate", status_code=202)
    def validate_model(spec: ModelValidation):
        return service.registry.submit(name=spec.name)

    @router.get("/models/{model_id}")
    def model(model_id: str):
        return service.registry.model(model_id)

    @router.post("/models/{model_id}/cancel")
    def cancel_model(model_id: str):
        return service.registry.cancel(model_id)

    @router.post("/preview")
    def preview(spec: ExecutionCreate):
        return service.preview(spec.model_dump())

    @router.post("", status_code=201)
    def create(spec: ExecutionCreate, idempotency_key: str | None = Header(default=None)):
        return service.create(spec.model_dump(), idempotency_key)

    @router.get("")
    def records(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        return service.list(offset=offset, limit=limit)

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return service.get(execution_id)

    @router.post("/{execution_id}/streams/{stream_id}/execute")
    def execute(execution_id: str, stream_id: str, spec: RunBudget):
        return service.enqueue(execution_id, stream_id, spec.model_dump(), resume=False)

    @router.post("/{execution_id}/streams/{stream_id}/resume")
    def resume(execution_id: str, stream_id: str, spec: RunBudget):
        return service.enqueue(execution_id, stream_id, spec.model_dump(), resume=True)

    @router.post("/{execution_id}/streams/{stream_id}/cancel")
    def cancel(execution_id: str, stream_id: str):
        return service.cancel(execution_id, stream_id)

    @router.get("/{execution_id}/streams/{stream_id}/attempts")
    def attempts(execution_id: str, stream_id: str, offset: int = Query(0, ge=0),
                 limit: int = Query(25, ge=1, le=100)):
        return service.attempts(execution_id, stream_id, offset=offset, limit=limit)

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{attempt_id}")
    def attempt(execution_id: str, stream_id: str, attempt_id: str):
        return service.attempt(execution_id, stream_id, attempt_id)

    @router.get("/{execution_id}/streams/{stream_id}/attempts/{attempt_id}/images/{phase}/{camera}")
    def image(execution_id: str, stream_id: str, attempt_id: str, phase: str, camera: str):
        return Response(service.image(execution_id, stream_id, attempt_id, phase, camera), media_type="image/png")

    app.include_router(router)
    return router
