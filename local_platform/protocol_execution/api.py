"""Explicit binding and execution endpoints for saved protocol metadata plans."""
from fastapi import APIRouter, Header, Query

from ..protocol_plans.api import BoundedRoute
from .models import ExecutionCreate


def mount_protocol_execution_api(app, service):
    router = APIRouter(prefix="/api/protocol-executions", tags=["protocol-execution"], route_class=BoundedRoute)

    @router.get("/options")
    def options(plan_id: str | None = None):
        return service.options(plan_id)

    @router.post("/preview")
    def preview(spec: ExecutionCreate):
        return service.preview(spec.model_dump())

    @router.post("", status_code=201)
    def create(spec: ExecutionCreate, idempotency_key: str | None = Header(default=None)):
        return service.create(spec.model_dump(), idempotency_key)

    @router.get("")
    def records(plan_id: str | None = None, offset: int = Query(default=0, ge=0),
                limit: int = Query(default=50, ge=1, le=100)):
        return service.list(plan_id=plan_id, offset=offset, limit=limit)

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return service.get(execution_id)

    @router.get("/{execution_id}/cases")
    def cases(execution_id: str, offset: int = Query(default=0, ge=0),
              limit: int = Query(default=100, ge=1, le=200)):
        return service.cases(execution_id, offset=offset, limit=limit)

    @router.post("/{execution_id}/execute")
    def execute(execution_id: str):
        return service.execute(execution_id)

    @router.get("/{execution_id}/cases/{case_id}")
    def case(execution_id: str, case_id: str):
        return service.case(execution_id, case_id)

    @router.post("/{execution_id}/resume")
    def resume(execution_id: str):
        return service.resume(execution_id)

    @router.post("/{execution_id}/cancel")
    def cancel(execution_id: str):
        return service.cancel(execution_id)

    app.include_router(router)
    return router
