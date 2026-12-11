"""HTTP controls for durable batches of existing frozen local plans."""
from typing import Literal

from fastapi import Header, Query

from .models import BatchRequest


def mount_generation_batches_api(app, service):
    @app.get("/api/generation-tasks")
    def tasks(kind: Literal["all", "generation", "batch"] = "all", q: str = Query("", max_length=200),
              page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
              archived: bool | None = None,
              status: Literal["queued", "running", "succeeded", "partial", "failed", "cancelled", "interrupted",
                              "ready", "cancelling", "blocked", "budget_exhausted"] | None = None):
        return service.task_page(kind, q, page, page_size, status, archived=archived)

    @app.get("/api/generation-batches/options")
    def options(page: int = Query(default=1, ge=1), page_size: int = Query(default=50, ge=1, le=100),
                kind: Literal["generation"] | None = None, q: str = Query(default="", max_length=200)):
        return service.options(page=page, page_size=page_size, kind=kind, q=q)

    @app.post("/api/generation-batches/preview")
    def preview(request: BatchRequest):
        return service.preview(request.model_dump(mode="json"))

    @app.post("/api/generation-batches", status_code=201)
    def create(request: BatchRequest, idempotency_key: str | None = Header(default=None)):
        return service.create(request.model_dump(mode="json"), idempotency_key)

    @app.get("/api/generation-batches")
    def batches(page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100),
                status: Literal["READY", "RUNNING", "CANCELLING", "CANCELLED", "COMPLETE", "PARTIAL", "BLOCKED", "BUDGET_EXHAUSTED"] | None = None,
                archived: bool | None = None, q: str = Query(default="", max_length=200)):
        return service.list(page=page, page_size=page_size, status=status, archived=archived, q=q)

    @app.get("/api/generation-batches/{batch_id}")
    def get(batch_id: str):
        return service.get(batch_id)

    @app.post("/api/generation-batches/{batch_id}/start", status_code=202)
    def start(batch_id: str, idempotency_key: str | None = Header(default=None)):
        return service.action(batch_id, "start", idempotency_key)

    @app.post("/api/generation-batches/{batch_id}/cancel", status_code=202)
    def cancel(batch_id: str, idempotency_key: str | None = Header(default=None)):
        return service.action(batch_id, "cancel", idempotency_key)

    @app.post("/api/generation-batches/{batch_id}/resume", status_code=202)
    def resume(batch_id: str, idempotency_key: str | None = Header(default=None)):
        return service.action(batch_id, "resume", idempotency_key)

    @app.post("/api/generation-batches/{batch_id}/archive")
    def archive(batch_id: str, idempotency_key: str | None = Header(default=None)):
        return service.action(batch_id, "archive", idempotency_key)
