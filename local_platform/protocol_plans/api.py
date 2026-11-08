"""Bounded local HTTP metadata API; deliberately contains no execution route."""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ..evaluation_protocols.catalog import protocol_retired
from .models import Archive, Create, Named, Selection
from .service import MAX_CASE_PAGE, MAX_OFFSET, MAX_PAGE

MAX_REQUEST_BYTES = 256 * 1024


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
                        raise HTTPException(413, "Protocol metadata request exceeds 256 KiB")
                data = bytearray()
                async for chunk in request.stream():
                    if len(data) + len(chunk) > MAX_REQUEST_BYTES:
                        raise HTTPException(413, "Protocol metadata request exceeds 256 KiB")
                    data.extend(chunk)
                request._body = bytes(data)
            return await handler(request)

        return bounded


def _require_current(protocol_id):
    if protocol_retired(protocol_id):
        raise HTTPException(410, "该协议已退役；旧方案仅供读取，请选择当前协议创建新方案")


def mount_protocol_plans_api(app, service):
    router = APIRouter(tags=["protocol-planning"], route_class=BoundedRoute)

    @router.get("/api/evaluation-protocols")
    def catalog():
        return service.catalog()

    @router.get("/api/evaluation-protocols/{protocol_id}")
    def protocol(protocol_id: str):
        return service.protocol(protocol_id)

    @router.post("/api/protocol-plans/preview")
    def preview(spec: Selection):
        _require_current(spec.protocol_id)
        return service.preview(spec.model_dump())

    def mount_records(prefix, kind):
        @router.get(prefix)
        def records(offset: int = Query(default=0, ge=0, le=MAX_OFFSET), limit: int = Query(default=50, ge=1, le=MAX_PAGE),
                    archived: bool | None = None):
            return service.list(kind=kind, offset=offset, limit=limit, archived=archived)

        @router.post(prefix, status_code=201)
        def create(spec: Create, idempotency_key: str | None = Header(default=None)):
            _require_current(spec.selection.protocol_id)
            return service.create(spec.model_dump(), idempotency_key, kind=kind)

        @router.get(prefix + "/{record_id}")
        def get(record_id: str):
            return service.get(record_id, kind=kind)

        @router.get(prefix + "/{record_id}/cases")
        def cases(record_id: str, offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
                  limit: int = Query(default=100, ge=1, le=MAX_CASE_PAGE)):
            return service.cases(record_id, kind=kind, offset=offset, limit=limit)

        @router.get(prefix + "/{record_id}/export")
        def export(record_id: str):
            record = service.get(record_id, kind=kind, full=True)
            return JSONResponse(record, headers={"Content-Disposition": f'attachment; filename="{record["id"]}.json"'})

        @router.post(prefix + "/{record_id}/copy", status_code=201)
        def copy(record_id: str, spec: Named, idempotency_key: str | None = Header(default=None)):
            record = service.get(record_id, kind=kind)
            _require_current(record["plan"]["protocol"]["id"])
            return service.copy(record_id, spec.name, idempotency_key, kind=kind)

        @router.post(prefix + "/{record_id}/archive")
        def archive(record_id: str, spec: Archive):
            return service.archive(record_id, spec.archived, kind=kind)

    mount_records("/api/protocol-plans", "plan")
    mount_records("/api/protocol-task-sets", "task_set")
    app.include_router(router)
    return router
