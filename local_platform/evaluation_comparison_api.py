"""Bounded, read-only reports over saved protocol execution records."""
from typing import Annotated

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .protocol_plans.api import BoundedRoute


ExecutionId = Annotated[str, StringConstraints(min_length=1, max_length=128,
    pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")]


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
        return JSONResponse(service.compare(spec.execution_ids), headers={"Cache-Control": "no-store"})

    app.include_router(router)
    return router
