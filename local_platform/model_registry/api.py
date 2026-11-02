"""Model declaration APIs; actual protocol execution is injected by the host."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.routing import APIRoute

from .models import (DeploymentCreate, FamilyCreate, FamilyUpdate, Identifier,
                     ValidationRequest, VersionCreate)

MAX_REQUEST_BYTES = 64 * 1024


class BoundedRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            if request.method in {"POST", "PUT", "PATCH"}:
                length = request.headers.get("content-length")
                if length is not None:
                    try:
                        size = int(length)
                        if size < 0:
                            raise ValueError
                    except ValueError as exc:
                        raise HTTPException(400, "Invalid Content-Length") from exc
                    if size > MAX_REQUEST_BYTES:
                        raise HTTPException(413, "Model registry request exceeds 64 KiB")
                data = bytearray()
                async for chunk in request.stream():
                    if len(data) + len(chunk) > MAX_REQUEST_BYTES:
                        raise HTTPException(413, "Model registry request exceeds 64 KiB")
                    data.extend(chunk)
                request._body = bytes(data)
            return await handler(request)

        return bounded


Page = Annotated[int, Query(ge=1, le=1000000)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str | None, Query(max_length=200)]


def mount_model_registry_api(app, registry, validate=None, current_identity=None):
    router = APIRouter(prefix="/api/model-registry", tags=["model-registry"], route_class=BoundedRoute)

    def model(version_id):
        identity = current_identity() if current_identity else None
        return registry.model(version_id, consumer_runtime_identity=identity)

    def views(page):
        identity = current_identity() if current_identity else None
        return {**page, "items": [registry.model(item["id"], consumer_runtime_identity=identity)
                                  for item in page["items"]]}

    @router.get("/capabilities")
    def capabilities():
        return {**registry.capabilities(), "validation_available": validate is not None}

    @router.get("/families")
    def families(page: Page = 1, page_size: PageSize = 20, q: Search = None, archived: bool | None = None,
                 algorithm: Annotated[str | None, Query(max_length=128)] = None):
        return registry.list_families(page=page, page_size=page_size, q=q, archived=archived, algorithm=algorithm)

    @router.post("/families", status_code=201)
    def create_family(spec: FamilyCreate):
        return registry.create_family(**spec.model_dump())

    @router.get("/families/{family_id}")
    def family(family_id: Identifier):
        return registry.get_family(family_id)

    @router.patch("/families/{family_id}")
    def update_family(family_id: Identifier, spec: FamilyUpdate):
        return registry.update_family(family_id, **spec.model_dump())

    @router.post("/families/{family_id}/versions", status_code=201)
    def create_version(family_id: Identifier, spec: VersionCreate):
        return registry.create_version(family_id, **spec.model_dump(mode="json", exclude_none=True))

    @router.get("/families/{family_id}/versions")
    def family_versions(family_id: Identifier, page: Page = 1, page_size: PageSize = 20,
                        q: Search = None, algorithm: Annotated[str | None, Query(max_length=128)] = None):
        return views(registry.list_versions(family_id=family_id, page=page, page_size=page_size, q=q, algorithm=algorithm))

    @router.get("/versions")
    def versions(page: Page = 1, page_size: PageSize = 20, q: Search = None,
                 family_id: Identifier | None = None, archived: bool | None = None,
                 algorithm: Annotated[str | None, Query(max_length=128)] = None):
        return views(registry.list_versions(family_id=family_id, page=page, page_size=page_size,
                                            q=q, archived=archived, algorithm=algorithm))

    @router.get("/versions/{version_id}")
    def version(version_id: Identifier):
        return model(version_id)

    @router.post("/versions/{version_id}/deployments", status_code=201)
    def create_deployment(version_id: Identifier, spec: DeploymentCreate):
        return registry.create_deployment(version_id, **spec.model_dump())

    @router.get("/versions/{version_id}/deployments")
    def deployments(version_id: Identifier, page: Page = 1, page_size: PageSize = 20):
        return registry.list_deployments(version_id, page=page, page_size=page_size)

    @router.get("/deployments/{deployment_id}")
    def deployment(deployment_id: Identifier):
        return registry.get_deployment(deployment_id)

    @router.post("/versions/{version_id}/validate", status_code=202)
    def run_validation(version_id: Identifier, spec: ValidationRequest,
                       idempotency_key: Annotated[str | None, Header(max_length=128,
                           pattern=r"^[A-Za-z0-9_.:-]{1,128}$")] = None):
        version = registry.get_version(version_id)
        deployment = registry.get_deployment(spec.deployment_id)
        if deployment["version_id"] != version_id:
            raise HTTPException(409, "Deployment belongs to a different model version")
        if version["archived"]:
            raise HTTPException(409, "Archived model families cannot be validated")
        if validate is None:
            raise HTTPException(503, "Protocol I/O validation service is unavailable")
        return validate(version_id, spec.deployment_id, idempotency_key=idempotency_key)

    @router.get("/versions/{version_id}/validations")
    def validations(version_id: Identifier, page: Page = 1, page_size: PageSize = 20,
                    deployment_id: Identifier | None = None):
        return registry.list_validations(version_id, deployment_id=deployment_id, page=page, page_size=page_size)

    @router.get("/validations/{validation_id}")
    def validation(validation_id: Identifier):
        return registry.get_validation(validation_id)

    app.include_router(router)
    return router
