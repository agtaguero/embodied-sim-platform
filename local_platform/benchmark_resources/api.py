"""Official resources expose no registration, edit or deletion endpoints."""
from typing import Literal
from zipfile import BadZipFile

from fastapi import APIRouter, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from .files import file_error


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    seed: int = Field(default=42, ge=0, le=2**31 - 1)


def mount_benchmark_resources_api(app, service):
    router = APIRouter(prefix='/api/benchmark-resources', tags=['benchmark-resources'])

    @router.get('')
    def summary():
        return service.summary()

    @router.get('/{benchmark}')
    def listing(benchmark: str, kind: Literal['task', 'asset'] = 'task', query: str = Query('', max_length=300),
                page: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=100),
                collection: str = '', refresh: bool = False):
        return service.listing(benchmark, kind, query, page, page_size, collection, refresh)

    @router.get('/{benchmark}/assets/{identifier}/bundle')
    def bundle(benchmark: str, identifier: str):
        try:
            return service.bundle(benchmark, identifier)
        except (OSError, ValueError, KeyError, SyntaxError, BadZipFile) as exc:
            raise file_error(exc) from exc

    @router.get('/{benchmark}/assets/{identifier}/file')
    def file(benchmark: str, identifier: str, path: str = Query(max_length=1000), sha256: str = Query(pattern='^[a-f0-9]{64}$')):
        try:
            raw = service.content(benchmark, identifier, path, sha256)
        except (OSError, ValueError, KeyError, SyntaxError, BadZipFile) as exc:
            raise file_error(exc) from exc
        return Response(raw, media_type='application/octet-stream', headers={'ETag': '"' + sha256 + '"',
                        'Cache-Control': 'private, no-cache', 'X-Content-Type-Options': 'nosniff'})

    @router.get('/{benchmark}/tasks/{identifier}/previews')
    def previews(benchmark: str, identifier: str):
        return service.previews(benchmark, identifier)

    @router.post('/{benchmark}/tasks/{identifier}/previews', status_code=202)
    def preview(benchmark: str, identifier: str, request: PreviewRequest, idempotency_key: str = Header(min_length=1, max_length=200)):
        return service.start_preview(benchmark, identifier, request.seed, idempotency_key)

    @router.post('/{benchmark}/tasks/{identifier}/previews/{run_id}/cancel')
    def cancel_preview(benchmark: str, identifier: str, run_id: str):
        return service.cancel_preview(benchmark, identifier, run_id)

    @router.get('/{benchmark}/{kind}/{identifier}')
    def detail(benchmark: str, kind: Literal['task', 'asset'], identifier: str):
        return service.detail(benchmark, kind, identifier)

    app.include_router(router)
