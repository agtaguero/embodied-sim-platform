"""Configuration trials do not enter benchmark score or dataset publication APIs."""
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field, StringConstraints

from ..resources.models import Reference, StrictModel


class TemplateRequest(StrictModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)] = "Panda 推方块"


class SampleRequest(StrictModel):
    task: Reference
    seed: int = Field(default=0, ge=0, le=2**63 - 1)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] = "原生初态"


class TrialRequest(StrictModel):
    instance: Reference
    max_steps: int | None = Field(default=None, ge=1, le=120)
    render: bool = False


def mount_resource_execution_api(app, service):
    router = APIRouter(prefix="/api/resource-execution", tags=["resource-execution"])

    @router.get("/templates")
    def templates():
        return service.templates()

    @router.post("/templates/panda-push", status_code=201)
    def create(request: TemplateRequest):
        return service.create_template(request.name)

    @router.post("/validate")
    def validate(ref: Reference):
        return service.validate(ref.model_dump(mode="json"))

    @router.post("/instances", status_code=201)
    def sample(request: SampleRequest):
        return service.sample(request.task.model_dump(mode="json"), request.seed, request.name)

    @router.post("/trials", status_code=201)
    def trial(request: TrialRequest):
        return service.trial(request.instance.model_dump(mode="json"), max_steps=request.max_steps, render=request.render)

    @router.get("/trials")
    def trials(page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100)):
        return service.list(page, page_size)

    @router.get("/trials/{trial_id}")
    def get(trial_id: str):
        return service.get(trial_id)

    @router.delete("/trials/{trial_id}")
    def delete(trial_id: str):
        return service.delete(trial_id)

    app.include_router(router)
