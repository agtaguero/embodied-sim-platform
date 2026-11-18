"""Stream bytes against an immutable resource version, without archive extraction."""
from contextlib import ExitStack
import hashlib

from anyio import CancelScope

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from local_platform.downloads import attachment

from .service import CHUNK_BYTES


async def close_transfer(handle):
    # Disconnects can cancel the request while its storage reservation still needs releasing.
    with CancelScope(shield=True):
        await run_in_threadpool(handle.close)


class VerifiedFileResponse(StreamingResponse):
    """Own the verified descriptor through all ASGI exits, including disconnects."""
    def __init__(self, handle, stream, **kwargs):
        self.handle = handle
        def chunks():
            yield from iter(lambda: stream.read(CHUNK_BYTES), b'')
        super().__init__(chunks(), **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await close_transfer(self.handle)


def mount_resource_files_api(app, service):
    router = APIRouter(prefix='/api/resource-files/{resource_id}/versions/{version_id}', tags=['resource-files'])

    @router.get('')
    def status(resource_id: str, version_id: str):
        return service.status(resource_id, version_id)

    @router.put('/content')
    async def upload(resource_id: str, version_id: str, request: Request, path: str = Query(max_length=500)):
        file, temporary = await run_in_threadpool(service.begin_upload, resource_id, version_id, path)
        try:
            length = request.headers.get('content-length')
            if length is not None and (not length.isdecimal() or int(length) != file['size_bytes']):
                raise HTTPException(422, 'Content-Length与文件声明不符')
            size, digest = 0, hashlib.sha256()
            async for chunk in request.stream():
                size += len(chunk)
                if size > file['size_bytes']:
                    raise HTTPException(413, '上传内容超过文件声明的长度')
                digest.update(chunk)
                await run_in_threadpool(temporary.write, chunk)
            return await run_in_threadpool(service.finish_upload, resource_id, version_id, file, temporary, size, digest.hexdigest())
        finally:
            await close_transfer(temporary)

    @router.get('/content')
    def download(resource_id: str, version_id: str, path: str = Query(max_length=500)):
        handle = ExitStack()
        try:
            handle.enter_context(service.gc.lease())
            file = service.declaration(resource_id, version_id, path)
            stream = handle.enter_context(service.open_verified(file))
        except BaseException:
            handle.close()
            raise
        return VerifiedFileResponse(handle, stream, media_type='application/octet-stream', headers={
            'Content-Length': str(file['size_bytes']), 'X-Content-Type-Options': 'nosniff',
            'Content-Disposition': attachment(path),
            'ETag': '"' + file['sha256'] + '"', 'Cache-Control': 'no-store'})

    @router.post('/checks', status_code=201)
    def check(resource_id: str, version_id: str):
        return service.check(resource_id, version_id)

    @router.get('/checks')
    def checks(resource_id: str, version_id: str):
        return service.checks(resource_id, version_id)

    app.include_router(router)
    return router
