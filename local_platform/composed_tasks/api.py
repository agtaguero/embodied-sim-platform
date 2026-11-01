from fastapi import APIRouter, Query
from pydantic import Field, field_validator

from ..resources.models import StrictModel, Reference, Identifier, JsonObject


class NamedRequest(StrictModel):
    name: str = Field(min_length=1, max_length=200)

    @field_validator('name')
    @classmethod
    def nonblank(cls, value):
        if not value.strip(): raise ValueError('名称不能为空白')
        return value.strip()


class CreateRequest(NamedRequest):
    scene: Reference
    robot_node_id: Identifier
    object_node_id: Identifier
    goal_node_id: Identifier
    initialization_parameters: JsonObject | None = None
    success_parameters: JsonObject | None = None
    max_steps: int | None = Field(default=None, ge=1, le=600)


class ValidateRequest(StrictModel):
    ref: Reference


class SampleRequest(NamedRequest):
    task: Reference
    seed: int = Field(default=0, ge=0, le=2**63-1)


class TrialRequest(StrictModel):
    instance: Reference
    max_steps: int | None = Field(default=None, ge=1, le=600)
    render: bool = False


def mount_composed_tasks_api(app, service):
    router = APIRouter(prefix='/api/composed-tasks', tags=['composed-tasks'])

    @router.get('/capabilities')
    def capabilities(): return service.capabilities()

    @router.post('/tasks', status_code=201)
    def create(request: CreateRequest): return service.create_task(**request.model_dump(mode='json'))

    @router.post('/validate')
    def validate(request: ValidateRequest): return service.validate(request.ref.model_dump(mode='json'))

    @router.post('/sample', status_code=201)
    def sample(request: SampleRequest): return service.sample(**request.model_dump(mode='json'))

    @router.post('/trials', status_code=201)
    def trial(request: TrialRequest): return service.trial(**request.model_dump(mode='json'))

    @router.get('/trials')
    def trials(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
        return service.trials(page, page_size)

    @router.get('/trials/{trial_id}')
    def get(trial_id: str): return service.get_trial(trial_id)

    @router.delete('/trials/{trial_id}')
    def delete(trial_id: str): return service.delete_trial(trial_id)

    app.include_router(router)
    return router
