"""Registration API. No routes here acquire, inspect, execute, or delete files."""
from fastapi import Header, Query

from .models import ArchiveVersion, DeriveVersion, Reference, RegisterAsset


def mount_data_assets_api(app, service):
    @app.get("/api/data-asset-sources")
    def sources():
        return service.sources()

    @app.get("/api/data-assets")
    def assets(query: str = Query(default="", max_length=200), benchmark_id: str = Query(default="", max_length=100),
               publication_kind: str = "", page: int = Query(default=1, ge=1),
               page_size: int = Query(default=20, ge=1, le=100)):
        return service.list_assets(query=query, benchmark_id=benchmark_id, publication_kind=publication_kind,
                                   page=page, page_size=page_size)

    @app.post("/api/data-assets", status_code=201)
    def register(spec: RegisterAsset, idempotency_key: str | None = Header(default=None)):
        return service.register(spec.model_dump(), idempotency_key)

    @app.get("/api/data-assets/{asset_id}")
    def asset(asset_id: str):
        return service.asset(asset_id)

    @app.get("/api/data-assets/{asset_id}/versions")
    def versions(asset_id: str):
        return {"items": service.asset(asset_id)["versions"]}

    @app.post("/api/data-assets/{asset_id}/versions", status_code=201)
    def derive(asset_id: str, spec: DeriveVersion, idempotency_key: str | None = Header(default=None)):
        return service.derive(asset_id, spec.model_dump(), idempotency_key)

    @app.get("/api/data-asset-versions/{version_id}")
    def version(version_id: str):
        return service.version(version_id)

    @app.get("/api/data-asset-versions/{version_id}/references")
    def references(version_id: str):
        return service.references(version_id)

    @app.post("/api/data-asset-versions/{version_id}/references", status_code=201)
    def add_reference(version_id: str, spec: Reference):
        return service.add_reference(version_id, spec.model_dump())

    @app.delete("/api/data-asset-versions/{version_id}/references")
    def remove_reference(version_id: str, spec: Reference):
        return service.remove_reference(version_id, spec.model_dump())

    @app.put("/api/data-asset-versions/{version_id}/archived")
    def archive(version_id: str, spec: ArchiveVersion):
        return service.archive(version_id, spec.model_dump())
