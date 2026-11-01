from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field


class CompositionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    steps: int = Field(default=10, ge=1, le=100)
    seed: int = Field(default=0, ge=0, le=2**63 - 1)


def mount_scene_composition_api(app, service):
    router = APIRouter(prefix='/api/scene-compositions', tags=['scene-compositions'])

    @router.get('/capabilities')
    def capabilities(): return service.capabilities()

    @router.get('/reports/{report_id}/geometry')
    def geometry(report_id: str): return service.geometry(report_id)

    @router.get('/{resource_id}/versions/{version_id}')
    def history(resource_id: str, version_id: str): return service.history(resource_id, version_id)

    @router.post('/{resource_id}/versions/{version_id}', status_code=201)
    def inspect(resource_id: str, version_id: str, request: CompositionRequest):
        return service.inspect(resource_id, version_id, request.steps, settings={'seed': request.seed})

    app.include_router(router)
    return router
