"""Bounded composition requests and streamed complete frozen-plan downloads."""
from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse

from ..protocol_plans.api import BoundedRoute
from ..protocol_plans.models import Archive
from .models import Copy, Create, Dispatch, RunCreate


def mount_composed_evaluations_api(app, service):
    router = APIRouter(prefix="/api/composed-evaluations", tags=["composed-evaluations"], route_class=BoundedRoute)

    @router.get("/options")
    def options(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100)):
        return service.options(offset=offset, limit=limit)

    @router.post("/preview")
    def preview(spec: Create):
        return service.preview(spec.model_dump())

    @router.get("/plans")
    def plans(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100), archived: bool | None = None):
        return service.list(offset=offset, limit=limit, archived=archived)

    @router.post("/plans", status_code=201)
    def create(spec: Create, idempotency_key: str | None = Header(default=None)):
        return service.create(spec.model_dump(), idempotency_key)

    @router.get("/plans/{plan_id}")
    def detail(plan_id: str):
        return service.get(plan_id)

    @router.post("/plans/{plan_id}/copy", status_code=201)
    def copy(plan_id: str, spec: Copy, idempotency_key: str | None = Header(default=None)):
        return service.copy(plan_id, spec.model_dump(), idempotency_key)

    @router.post("/plans/{plan_id}/archive")
    def archive(plan_id: str, spec: Archive):
        return service.archive(plan_id, spec.archived)

    @router.get("/plans/{plan_id}/export")
    def export(plan_id: str):
        # Verify before starting the response; sources are then read one at a time.
        service.get(plan_id)
        service.check_export(plan_id)
        return StreamingResponse(service.export(plan_id), media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="{plan_id}.json"'})

    @router.post("/plans/{plan_id}/runs", status_code=201)
    def create_run(plan_id: str, spec: RunCreate = RunCreate(), idempotency_key: str | None = Header(default=None)):
        return service.create_run(plan_id, idempotency_key)

    @router.get("/runs")
    def runs(plan_id: str | None = None, offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100)):
        return service.list_runs(plan_id=plan_id, offset=offset, limit=limit)

    @router.get("/runs/{run_id}")
    def run(run_id: str):
        return service.get_run(run_id)

    @router.post("/runs/{run_id}/execute")
    def execute(run_id: str, spec: Dispatch = Dispatch()):
        return service.execute(run_id, allow_partial=spec.allow_partial)

    @router.post("/runs/{run_id}/resume")
    def resume(run_id: str, spec: Dispatch = Dispatch()):
        return service.resume(run_id, allow_partial=spec.allow_partial)

    @router.post("/runs/{run_id}/cancel")
    def cancel(run_id: str):
        return service.cancel(run_id)

    app.include_router(router)
    return router
