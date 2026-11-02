from fastapi import APIRouter
from pydantic import Field

from ..resources.models import Reference, StrictModel


class SummaryRequest(StrictModel):
    references: list[Reference] = Field(min_length=1, max_length=20)


def mount_asset_capabilities_api(app, service):
    router = APIRouter(prefix='/api/asset-capabilities', tags=['asset-capabilities'])

    @router.post('/summaries')
    def summaries(request: SummaryRequest):
        """Read-only POST: bounded fixed references, no evidence creation."""
        return service.summaries([item.model_dump(mode='json') for item in request.references])

    @router.get('/{resource_id}/versions/{version_id}')
    def summary(resource_id: str, version_id: str):
        return service.get(resource_id, version_id)

    app.include_router(router)
    return router
