"""HTTP entry points for metadata registration, never native execution."""
import json

from fastapi import APIRouter, HTTPException, Query, Request
from typing import Literal
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .models import CopyRequest, Kind, ResourceContent, VersionRequest


def mount_resource_api(app, service):
    router = APIRouter(prefix="/api/resources", tags=["resources"])

    @router.get("")
    def resources(kind: Kind | None = None, query: str = Query(default="", max_length=300),
                  tag: str = Query(default="", max_length=80), page: int = Query(default=1, ge=1),
                  page_size: int = Query(default=20, ge=1, le=100),
                  origin: Literal['official', 'custom'] | None = None,
                  asset_type: Literal['robot', 'gripper', 'object', 'furniture', 'environment', 'material'] | None = None):
        return service.list(kind=kind, query=query, tag=tag, page=page, page_size=page_size, asset_type=asset_type, origin=origin)

    @router.post("", status_code=201)
    def create(spec: ResourceContent):
        return service.create(spec)

    @router.post("/import", status_code=201)
    async def import_metadata(request: Request):
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > 8 * 1024**2:
                raise HTTPException(413, "元数据包超过8 MiB")
            payload.extend(chunk)
        def load():
            try:
                return service.import_bundle(json.loads(payload))
            except (ValueError, ValidationError, RecursionError) as exc:
                raise HTTPException(422, "元数据包格式无效：" + str(exc)[:500]) from exc
        # Validation, digests and the repository transaction block; keep them off the event loop.
        return await run_in_threadpool(load)

    @router.get("/{resource_id}")
    def get(resource_id: str):
        return service.get(resource_id)

    @router.get("/{resource_id}/versions")
    def versions(resource_id: str):
        return service.versions(resource_id)

    @router.get("/{resource_id}/versions/{version_id}")
    def version(resource_id: str, version_id: str):
        return service.get(resource_id, version_id)

    @router.post("/{resource_id}/versions", status_code=201)
    def create_version(resource_id: str, spec: VersionRequest):
        return service.new_version(resource_id, spec.expected_version_id, spec.content)

    @router.post("/{resource_id}/copies", status_code=201)
    def copy(resource_id: str, spec: CopyRequest):
        return service.copy(resource_id, spec.name, spec.version_id)

    @router.get("/{resource_id}/compare")
    def compare(resource_id: str, left: str, right: str):
        return service.compare(resource_id, left, right)

    @router.get("/{resource_id}/references")
    def incoming(resource_id: str, version_id: str | None = None):
        return service.incoming(resource_id, version_id)

    @router.get("/{resource_id}/export")
    def export(resource_id: str, version_id: str | None = None):
        return service.export(resource_id, version_id)

    @router.delete("/{resource_id}/versions/{version_id}")
    def delete_version(resource_id: str, version_id: str):
        return service.delete(resource_id, version_id)

    @router.delete("/{resource_id}")
    def delete(resource_id: str):
        return service.delete(resource_id)

    app.include_router(router)
    return router
