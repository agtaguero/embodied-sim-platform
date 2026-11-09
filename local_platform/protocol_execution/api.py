"""Historical LIBERO case evidence; new evaluations use libero-executions."""
from fastapi import APIRouter, Query

from ..protocol_plans.api import BoundedRoute


def _historical(value):
    return {**value, "retired": True, "execution_available": False,
            "can_execute": False, "can_resume": False}


def mount_protocol_execution_api(app, service):
    router = APIRouter(prefix="/api/protocol-executions", tags=["protocol-execution"], route_class=BoundedRoute)

    @router.get("")
    def records(plan_id: str | None = None, offset: int = Query(default=0, ge=0),
                limit: int = Query(default=50, ge=1, le=100)):
        value = service.list(plan_id=plan_id, offset=offset, limit=limit)
        return {**value, "items": [_historical(row) for row in value["items"]]}

    @router.get("/{execution_id}")
    def detail(execution_id: str):
        return _historical(service.get(execution_id))

    @router.get("/{execution_id}/cases")
    def cases(execution_id: str, offset: int = Query(default=0, ge=0),
              limit: int = Query(default=100, ge=1, le=200)):
        return service.cases(execution_id, offset=offset, limit=limit)

    @router.get("/{execution_id}/cases/{case_id}")
    def case(execution_id: str, case_id: str):
        return service.case(execution_id, case_id)

    @router.post("/{execution_id}/cancel")
    def cancel(execution_id: str):
        return _historical(service.cancel(execution_id))

    app.include_router(router)
    return router
