"""Full dependency packages with bounded streaming and request-scoped temporary files."""
import os
import tempfile
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .packages import MAX_ARCHIVE_BYTES
from .service import CHUNK_BYTES


class ResourcePackageResponse(StreamingResponse):
    def __init__(self, archive, filename):
        self.archive = archive
        try:
            super().__init__(iter(lambda: archive.read(CHUNK_BYTES), b''), media_type='application/zip', headers={
                'Content-Length': str(os.fstat(archive.fileno()).st_size),
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(filename, safe=''),
                'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})
        except BaseException:
            archive.close()
            raise

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.archive.close()


def mount_resource_packages_api(app, service):
    router = APIRouter(prefix='/api/resource-packages', tags=['resource-packages'])

    @router.post('/import', status_code=201)
    async def import_package(request: Request):
        length = request.headers.get('content-length')
        if length is not None:
            if not length.isdecimal():
                raise HTTPException(422, 'Content-Length无效')
            if int(length) > MAX_ARCHIVE_BYTES:
                raise HTTPException(413, '资源文件包超过1 GiB + 16 MiB上传上限')
        # Keep the upload on the configured blob volume, not an implicit host /tmp.
        temporary = await run_in_threadpool(tempfile.NamedTemporaryFile, prefix='.package-upload-', dir=service.files.root)
        try:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise HTTPException(413, '资源文件包超过上传上限')
                await run_in_threadpool(temporary.write, chunk)
            if length is not None and size != int(length):
                raise HTTPException(422, '资源文件包实际长度与Content-Length不符')
            await run_in_threadpool(temporary.seek, 0)
            return await run_in_threadpool(service.import_archive, temporary)
        finally:
            temporary.close()

    @router.get('/{resource_id}/versions/{version_id}/export')
    def export_package(resource_id: str, version_id: str):
        archive = service.export(resource_id, version_id)
        return ResourcePackageResponse(archive, resource_id + '-' + version_id + '.zip')

    app.include_router(router)
    return router
