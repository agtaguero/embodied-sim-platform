"""Read-only v2 evidence and shared model qualification; no legacy execution routes."""
from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

from ..protocol_plans.api import BoundedRoute
from .models import ModelValidation


def _historical(value):
    return {**value, "retired": True, "can_execute": False, "can_resume": False,
            "streams": [{**row, "can_execute": False, "can_resume": False} for row in value.get("streams", [])]}


def mount_robotwin_execution_api(app, service):
    router = APIRouter(prefix="/api/robotwin-executions", tags=["robotwin-execution"], route_class=BoundedRoute)

    @router.get("/options")
    def options(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        value = service.options(offset=offset, limit=limit)
        for row in value["plans"]["items"]:
            row["executable"] = False
        return {**value, "retired": True}

    @router.post("/models/validate", status_code=202)
    def validate_model(spec: ModelValidation):
        return service.registry.submit(name=spec.name)

    @router.get("/models/{model_id}")
    def model(model_id: str):
        return service.registry.model(model_id)

    @router.post("/models/{model_id}/cancel")
    def cancel_model(model_id: str):
        return service.registry.cancel(model_id)


    @router.get("")
    def records(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        value = service.list(offset=offset, limit=limit)
        return {**value, "items": [_historical(row) for row in value["items"]]}

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return _historical(service.get(execution_id))


    @router.post("/{execution_id}/streams/{stream_id}/cancel")
    def cancel(execution_id: str, stream_id: str):
        return service.cancel(execution_id, stream_id)

    @router.get("/{execution_id}/streams/{stream_id}/candidates")
    def candidates(execution_id: str, stream_id: str, offset: int = Query(0, ge=0),
                   limit: int = Query(25, ge=1, le=100)):
        return service.candidates(execution_id, stream_id, offset=offset, limit=limit)

    @router.get("/{execution_id}/streams/{stream_id}/candidates/{seed}/{attempt}")
    def candidate(execution_id: str, stream_id: str, seed: int, attempt: int):
        return service.candidate(execution_id, stream_id, seed, attempt)

    @router.get("/{execution_id}/streams/{stream_id}/candidates/{seed}/{attempt}/images/{name}")
    def image(execution_id: str, stream_id: str, seed: int, attempt: int, name: str):
        return FileResponse(service.image(execution_id, stream_id, seed, attempt, name), media_type="image/png")

    app.include_router(router)
    return router
