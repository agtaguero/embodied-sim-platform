from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from .visual import visual_bundle
from .service import encoded


class InspectionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    steps: int = Field(default=10, ge=1, le=100)


def mount_asset_inspection_api(app, service):
    router = APIRouter(prefix='/api/asset-inspections', tags=['asset-inspections'])

    @router.get('/reports/{report_id}/geometry')
    def geometry(report_id: str):
        # Preserve canonical geometry bytes so list thumbnails can verify the
        # immutable report digest before parsing and rendering them.
        return Response(content=encoded(service.geometry(report_id)), media_type="application/json")

    @router.get('/{resource_id}/versions/{version_id}/visual-bundle')
    def visual(resource_id: str, version_id: str):
        return visual_bundle(service.files, resource_id, version_id)

    @router.get('/{resource_id}/versions/{version_id}')
    def history(resource_id: str, version_id: str):
        return service.history(resource_id, version_id)

    @router.post('/{resource_id}/versions/{version_id}', status_code=201)
    def inspect(resource_id: str, version_id: str, request: InspectionRequest, response: Response,
                prefer: str | None = Header(default=None), idempotency_key: str | None = Header(default=None)):
        if service.jobs is not None and any(item.strip().lower() == 'respond-async' for item in (prefer or '').split(',')):
            receipt = service.jobs.submit(resource_id, version_id, request.steps, idempotency_key)
            response.status_code = 202 if receipt['status'] in {'running','queued'} else 200
            response.headers['Location'] = f"/api/asset-inspections/{resource_id}/versions/{version_id}/requests/{receipt['id']}"
            return receipt
        return service.inspect(resource_id, version_id, request.steps)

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
