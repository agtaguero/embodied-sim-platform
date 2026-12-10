"""Official resources expose no registration, edit or deletion endpoints."""
import gzip
import hashlib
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
                collection: str = '', refresh: bool = False, native_id: str = Query('', max_length=240)):
        return service.listing(benchmark, kind, query, page, page_size, collection, refresh, native_id=native_id)

    @router.get('/{benchmark}/assets/{identifier}/bundle')
    def bundle(benchmark: str, identifier: str):
        try:
            return service.bundle(benchmark, identifier)
        except (OSError, ValueError, KeyError, SyntaxError, BadZipFile) as exc:
            raise file_error(exc) from exc

    @router.get('/{benchmark}/assets/{identifier}/file')
    def file(benchmark: str, identifier: str, path: str = Query(max_length=1000),
             sha256: str = Query(pattern='^[a-f0-9]{64}$'), part: int | None = Query(default=None, ge=0),
             accept: str = Header(default='')):
        try:
            if part is None:
                raw, etag = service.content(benchmark, identifier, path, sha256), sha256
            else:
                raw, etag = service.transfer_part(benchmark, identifier, path, sha256, part)
        except (OSError, ValueError, KeyError, SyntaxError, BadZipFile) as exc:
            raise file_error(exc) from exc
        media_type = 'application/octet-stream'
        headers = {'Cache-Control': 'private, no-cache', 'X-Content-Type-Options': 'nosniff'}
        if part is not None:
            headers['Vary'] = 'Accept'
            # Some sealed catalogues predate compression. The member gateways preserve
            # Accept but explicitly request identity HTTP content-coding at every hop.
            if len(raw) >= 4096 and 'application/gzip' in {media.strip() for media in accept.split(',')}:
                encoded = gzip.compress(raw, compresslevel=1, mtime=0)
                if len(encoded) < len(raw) * 0.9:
                    raw, media_type = encoded, 'application/gzip'
                    etag = hashlib.sha256(encoded).hexdigest()
        return Response(raw, media_type=media_type, headers={**headers, 'ETag': '"' + etag + '"'})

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
