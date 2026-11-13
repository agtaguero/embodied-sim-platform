"""Bounded, read-only reports over saved protocol execution records."""
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from local_platform.protocol_plans.api import BoundedRoute


ExecutionId = Annotated[str, StringConstraints(min_length=1, max_length=128,
    pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")]
ReportId = Annotated[str, StringConstraints(pattern=r"^pcr-[0-9a-f]{64}$")]


class ReportDownloadResponse(StreamingResponse):
    """Close the pinned file even when ASGI fails before iteration starts."""
    def __init__(self, stream, headers):
        self.stream = stream

        def chunks():
            while block := stream.read(64 * 1024):
                yield block

        super().__init__(chunks(), media_type="application/json", headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stream.close()


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    execution_ids: list[ExecutionId] = Field(min_length=2, max_length=4)

    @field_validator("execution_ids")
    @classmethod
    def distinct_records(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("请选择 2 至 4 条不同的冻结执行记录")
        return values


def mount_evaluation_comparison_api(app, service):
    router = APIRouter(tags=["evaluation-comparison"], route_class=BoundedRoute)

    @router.post("/api/protocol-comparisons")
    def compare(spec: ComparisonRequest):
        return JSONResponse(service.create(spec.execution_ids), headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparison-sources/robotwin-native")
    def native_sources(plan_id: str | None = None, offset: int = Query(default=0, ge=0),
                       limit: int = Query(default=10, ge=1, le=100)):
        return JSONResponse(service.core.native_choices(plan_id=plan_id, offset=offset, limit=limit),
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparison-sources/robocasa-native")
    def robocasa_sources(plan_id: str | None = None, offset: int = Query(default=0, ge=0),
                         limit: int = Query(default=10, ge=1, le=100)):
        return JSONResponse(service.core.robocasa_choices(plan_id=plan_id, offset=offset, limit=limit),
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparison-sources/native/{source}")
    def current_sources(source: str, plan_id: str | None = None, offset: int = Query(default=0, ge=0),
                        limit: int = Query(default=10, ge=1, le=100)):
        return JSONResponse(service.core.current_choices(source, plan_id=plan_id, offset=offset, limit=limit),
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparison-sources/executions/{execution_id}")
    def execution_source(execution_id: ExecutionId):
        return JSONResponse(service.core.execution_choice(execution_id), headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparisons/{report_id}")
    def report(report_id: ReportId):
        return JSONResponse(service.get(report_id), headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparisons/{report_id}/executions/{execution_id}/cases")
    def cases(report_id: ReportId, execution_id: ExecutionId,
              offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=100)):
        return JSONResponse(service.cases(report_id, execution_id, offset=offset, limit=limit),
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/protocol-comparisons/{report_id}/export")
    def export(report_id: ReportId):
        stream, headers = service.open_export(report_id)
        # The opened descriptor pins the immutable file even if cache eviction
        # occurs while the browser downloads it.
        return ReportDownloadResponse(stream, headers)

    app.include_router(router)
    return router
