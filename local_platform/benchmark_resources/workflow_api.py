"""Explicit writes create fixed references, never change official installations."""
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException
from pydantic import Field

from ..resources.models import StrictModel, Sha256


class ReferenceRequest(StrictModel):
    snapshot_sha256: Sha256
    create_task: bool = False
    name: str | None = Field(default=None, min_length=1, max_length=180)


def mount_benchmark_workflow_api(app, service):
    router = APIRouter(prefix='/api/benchmark-resources', tags=['benchmark-references'])

    @router.get('/{benchmark}/assets/{identifier}/reference-plan')
    def plan(benchmark: str, identifier: str):
        try:
            return service.plan(benchmark, identifier)
        except (OSError, ValueError, KeyError, BadZipFile) as exc:
            raise HTTPException(422, '资产引用检查失败：' + str(exc)[:350]) from exc

    @router.post('/{benchmark}/assets/{identifier}/references', status_code=201)
    def create(benchmark: str, identifier: str, request: ReferenceRequest):
        try:
            return service.create(benchmark, identifier, **request.model_dump())
        except (OSError, ValueError, KeyError, BadZipFile) as exc:
            raise HTTPException(422, '资产引用未完成：' + str(exc)[:350]) from exc

    app.include_router(router)
