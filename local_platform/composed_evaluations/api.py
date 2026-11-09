"""Historical composition reads, exports and cancellation; no old dispatch."""
from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from ..protocol_plans.api import BoundedRoute
from ..protocol_plans.models import Archive


def _historical(value):
    return {**value, "retired": True, "can_execute": False, "can_resume": False,
            "members": [{**row, "retired": True,
                         "execution": {**row["execution"], "execution_available": False,
                                       "can_execute": False, "can_resume": False}
                         if row.get("execution") else None} for row in value.get("members", [])]}


def mount_composed_evaluations_api(app, service):
    router = APIRouter(prefix="/api/composed-evaluations", tags=["composed-evaluations"], route_class=BoundedRoute)

    @router.get("/plans")
    def plans(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100), archived: bool | None = None):
        value = service.list(offset=offset, limit=limit, archived=archived)
        return {**value, "items": [_historical(row) for row in value["items"]]}

    @router.get("/plans/{plan_id}")
    def detail(plan_id: str):
        return _historical(service.get(plan_id))

    @router.post("/plans/{plan_id}/archive")
    def archive(plan_id: str, spec: Archive):
        return _historical(service.archive(plan_id, spec.archived))

    @router.get("/plans/{plan_id}/export")
    def export(plan_id: str):
        # Verify before starting the response; sources are then read one at a time.
        service.get(plan_id)
        service.check_export(plan_id)
        return StreamingResponse(service.export(plan_id), media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="{plan_id}.json"'})

    @router.get("/runs")
    def runs(plan_id: str | None = None, offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100)):
        value = service.list_runs(plan_id=plan_id, offset=offset, limit=limit)
        return {**value, "items": [_historical(row) for row in value["items"]]}

    @router.get("/runs/{run_id}")
    def run(run_id: str):
        return _historical(service.get_run(run_id))

    @router.post("/runs/{run_id}/cancel")
    def cancel(run_id: str):
        return _historical(service.cancel(run_id))

    app.include_router(router)
    return router
