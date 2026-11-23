"""Explicit, digest-bound resource byte collection and persistent history."""
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field


class ExecuteGC(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def mount_resource_gc_api(app, service, *, install_middleware=True):
    router = APIRouter(prefix='/api/resource-byte-gc', tags=['resource-byte-gc'])

    @router.post('/preview', status_code=201)
    def preview():
        return service.preview()

    @router.get('')
    def history():
        return service.history()

    @router.get('/deletions')
    def deletions():
        import json
        with service.repo.lock:
            rows = service.repo.db.execute('SELECT document FROM resource_deletions ORDER BY created_at DESC LIMIT 100').fetchall()
        return {'items': [json.loads(row[0]) for row in rows]}

    @router.get('/{identifier}')
    def get(identifier: str):
        return service.get(identifier)

    @router.post('/{identifier}/execute')
    def execute(identifier: str, request: ExecuteGC):
        return service.execute(identifier, request.sha256)

    app.include_router(router)
    if install_middleware:
        app.add_middleware(ResourceStorageLeaseMiddleware, collector=lambda: service)


class ResourceStorageLeaseMiddleware:
    """Hold a storage read lease until the full ASGI response (including disconnect)."""
    prefixes = ('/api/resource-files/', '/api/resource-packages/', '/api/asset-inspections/',
                '/api/scene-compositions/', '/api/composed-tasks/')

    def __init__(self, app, collector):
        self.app, self.collector = app, collector

    async def __call__(self, scope, receive, send):
        from fastapi import HTTPException
        from fastapi.responses import JSONResponse
        if scope['type'] != 'http' or not scope.get('path', '').startswith(self.prefixes):
            return await self.app(scope, receive, send)
        lease = self.collector().lease()
        try:
            lease.__enter__()
        except HTTPException as exc:
            return await JSONResponse({'detail': exc.detail}, status_code=exc.status_code)(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            lease.__exit__(None, None, None)
