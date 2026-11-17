"""Registration and server-owned published dataset association APIs."""
from fastapi import Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from local_platform.downloads import attachment

from .models import ArchiveVersion, DeriveVersion, PublishedDataset, Reference, RegisterAsset


def mount_data_assets_api(app, service):
    def acquisition():
        if service.acquisitions is None:
            raise HTTPException(503, "官方获取服务尚未配置")
        return service.acquisitions

    from .models import OfficialAcquisition

    @app.post("/api/official-acquisitions", status_code=202)
    def acquire_official(spec: OfficialAcquisition, idempotency_key: str | None = Header(default=None)):
        return acquisition().acquire(spec.model_dump(), idempotency_key)

    @app.get("/api/official-acquisitions/{operation_id}")
    def acquisition_operation(operation_id: str):
        return acquisition().operation(operation_id)

    @app.post("/api/official-acquisitions/{operation_id}/cancel")
    def cancel_acquisition(operation_id: str):
        return acquisition().cancel(operation_id)

    @app.post("/api/official-acquisitions/{operation_id}/retry", status_code=202)
    def retry_acquisition(operation_id: str):
        return acquisition().retry(operation_id)

    @app.get("/api/data-asset-versions/{version_id}/acquisitions")
    def version_acquisitions(version_id: str):
        return acquisition().operations(version_id)

    @app.post("/api/data-asset-versions/{version_id}/check-official", status_code=202)
    def check_official(version_id: str):
        return acquisition().check(version_id)

    @app.get("/api/data-asset-versions/{version_id}/official-file")
    def official_file(version_id: str):
        stream, name, size, checksum = acquisition().open_file(version_id)
        def chunks():
            try:
                while block := stream.read(1024**2):
                    yield block
            finally:
                stream.close()
        return StreamingResponse(chunks(), media_type="application/octet-stream", headers={
            "Content-Length":str(size), "ETag":'"'+checksum+'"',
            "Content-Disposition":attachment(name)}, background=BackgroundTask(stream.close))

    def compositions():
        value = getattr(service, "compositions", None)
        if value is None:
            raise HTTPException(503, "托管数据组合服务尚未配置")
        return value

    from .models import CompositionPreview, CompositionPublish

    @app.post("/api/data-asset-compositions/preview")
    def composition_preview(spec: CompositionPreview):
        return compositions().preview(spec.model_dump())

    @app.post("/api/data-asset-compositions", status_code=202)
    def publish_composition(spec: CompositionPublish, idempotency_key: str | None = Header(default=None)):
        return compositions().publish(spec.model_dump(), idempotency_key)

    @app.get("/api/data-asset-compositions/{operation_id}")
    def composition_operation(operation_id: str):
        return compositions().operation(operation_id)

    @app.post("/api/data-asset-compositions/{operation_id}/retry", status_code=202)
    def retry_composition(operation_id: str):
        return compositions().retry(operation_id)

    def managed():
        if service.dataset_assets is None:
            raise HTTPException(503, "已发布数据集关联服务尚未配置")
        return service.dataset_assets

    @app.get("/api/data-asset-sources")
    def sources():
        return service.sources()

    @app.get("/api/data-assets")
    def assets(query: str = Query(default="", max_length=200), benchmark_id: str = Query(default="", max_length=100),
               publication_kind: str = "", page: int = Query(default=1, ge=1),
               page_size: int = Query(default=20, ge=1, le=100)):
        return service.list_assets(query=query, benchmark_id=benchmark_id, publication_kind=publication_kind,
                                   page=page, page_size=page_size)

    from .browse import AssetBrowser
    browser = AssetBrowser(service)

    @app.get("/api/data-assets/browse")
    def browse(mode: str = "datasets", query: str = Query(default="", max_length=200),
               benchmark_id: str = Query(default="", max_length=100), kind: str = "",
               dataset_id: str = Query(default="", max_length=200), usable: bool = False,
               page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100)):
        return browser.read(mode=mode, query=query, benchmark_id=benchmark_id, kind=kind,
                            dataset_id=dataset_id, usable=usable, page=page, page_size=page_size)

    @app.post("/api/data-assets", status_code=201)
    def register(spec: RegisterAsset, idempotency_key: str | None = Header(default=None)):
        return service.register(spec.model_dump(), idempotency_key)

    @app.post("/api/data-assets/from-dataset", status_code=201)
    def from_dataset(spec: PublishedDataset):
        return managed().bind_existing(spec.model_dump())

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

    @app.post("/api/data-asset-versions/{version_id}/check-managed")
    def check_managed(version_id: str):
        return managed().check(version_id)

    @app.get("/api/data-asset-versions/{version_id}/managed-files/{path:path}")
    def managed_file(version_id: str, path: str):
        return Response(managed().read_file(version_id, path), media_type="application/octet-stream")
