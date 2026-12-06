from fastapi import APIRouter, Header, HTTPException, Response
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
    def inspect(resource_id: str, version_id: str, request: CompositionRequest, response: Response,
                prefer: str | None = Header(default=None), idempotency_key: str | None = Header(default=None)):
        if service.jobs is not None and 'respond-async' in [part.strip().lower() for part in (prefer or '').split(',')]:
            receipt = service.jobs.submit(resource_id, version_id, request.steps, idempotency_key, settings={'seed': request.seed})
            response.status_code = 202 if receipt['status'] in {'queued', 'running'} else 200
            response.headers['Location'] = f"/api/scene-compositions/{resource_id}/versions/{version_id}/requests/{receipt['id']}"
            return receipt
        return service.inspect(resource_id, version_id, request.steps, settings={'seed': request.seed})

    @router.get('/{resource_id}/versions/{version_id}/requests/{identifier}')
    def progress(resource_id: str, version_id: str, identifier: str):
        if service.jobs is None:
            raise HTTPException(404, '检查请求不存在')
        return service.jobs.get(resource_id, version_id, identifier)

    @router.post('/{resource_id}/versions/{version_id}/requests/{identifier}/cancel')
    def cancel(resource_id: str, version_id: str, identifier: str):
        if service.jobs is None:
            raise HTTPException(404, '检查请求不存在')
        return service.jobs.cancel(resource_id, version_id, identifier)

    app.include_router(router)
    return router
