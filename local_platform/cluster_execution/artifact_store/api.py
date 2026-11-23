"""Authenticated artifact uploads and downloads for the split control plane."""

from pathlib import Path
import os
from uuid import UUID

from fastapi import Header, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from local_platform.cluster_execution.api import invoke
from .repository import ArtifactStore, artifact_ref
from .storage import S3Versions
from .transfers import Transfers


class FileDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    size_bytes: int = Field(ge=0, strict=True)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(ge=1, le=1, strict=True)
    files: list[FileDeclaration]
    previous_ref: str | None = None


class FileTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    part: int | None = Field(default=None, ge=1, le=10000)


class FileVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    version_id: str


def configured_artifacts(ledger):
    filename = os.environ.get("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE")
    if not filename:
        return None
    objects = S3Versions(Path(filename), allow_http=os.environ.get("SIM_PLATFORM_ARTIFACT_ALLOW_HTTP") == "1")
    try:
        return ArtifactStore(
            ledger, objects, max_bytes=int(os.environ.get("SIM_PLATFORM_ARTIFACT_MAX_BYTES", 16 * 1024**3))
        )
    except BaseException:
        objects.close()
        raise


def mount_artifact_api(app, provider):
    def store():
        result = provider()
        if result is None:
            raise HTTPException(503, "Versioned artifact storage is unavailable")
        return result

    @app.post("/api/v2/artifact-uploads", status_code=201)
    def open_upload(body: UploadRequest, idempotency_key: str = Header(min_length=1, max_length=128)):
        return invoke(
            store().open_upload,
            "default",
            "team",
            idempotency_key,
            [v.model_dump() for v in body.files],
            previous_ref=body.previous_ref,
        )

    @app.post("/api/v2/artifact-uploads/{upload}/ticket")
    def ticket(upload: UUID, body: FileTicket):
        return invoke(Transfers(store()).ticket, str(upload), "default", "team", body.path, part=body.part)

    @app.get("/api/v2/artifact-uploads/{upload}/progress")
    def progress(upload: UUID, path: str):
        return invoke(Transfers(store()).progress, str(upload), "default", "team", path)

    @app.post("/api/v2/artifact-uploads/{upload}/confirm")
    def confirm(upload: UUID, body: FileVersion):
        return invoke(store().confirm, str(upload), "default", "team", body.path, body.version_id)

    @app.post("/api/v2/artifact-uploads/{upload}/complete-file")
    def complete_file(upload: UUID, body: FileTicket):
        return invoke(Transfers(store()).complete, str(upload), "default", "team", body.path)

    @app.post("/api/v2/artifact-uploads/{upload}/seal")
    def seal(upload: UUID):
        return invoke(store().seal, str(upload), "default", "team")

    @app.post("/api/v2/artifact-uploads/{upload}/discard")
    def discard(upload: UUID):
        from .garbage import discard_upload

        return invoke(discard_upload, store(), str(upload), "default", "team")

    @app.get("/api/v2/artifacts/{artifact}/revisions/{revision}")
    def manifest(artifact: UUID, revision: int):
        return invoke(store().readable_manifest, "default", artifact_ref("default", artifact, revision))

    @app.get("/api/v2/artifacts/{artifact}/revisions/{revision}/download")
    def download(artifact: UUID, revision: int, path: str):
        url = invoke(store().download, "default", artifact_ref("default", artifact, revision), path)
        return RedirectResponse(url, status_code=307, headers={"Cache-Control": "private, no-store"})
