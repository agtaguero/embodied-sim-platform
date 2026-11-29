"""Object capabilities scoped to a verified worker Pod and its frozen attempt."""

from typing import Literal
from uuid import UUID

from fastapi import Header, HTTPException
from pydantic import Field

from ..api import WorkerCallback, identity, invoke
from ..artifacts import OBJECT_SCHEMA
from ..models import AttemptFenced
from .api import FileDeclaration
from .transfers import Transfers


class InputPage(WorkerCallback):
    area: Literal["bundle", "model", "source-package"] = "bundle"
    offset: int = Field(default=0, ge=0, strict=True)


class Plan(WorkerCallback):
    files: list[FileDeclaration]


class Transfer(WorkerCallback):
    upload_id: UUID
    action: Literal["ticket", "progress", "confirm", "complete-file", "seal"]
    path: str | None = None
    version_id: str | None = None
    part: int | None = Field(default=None, ge=1, le=10000, strict=True)


def stage_inputs(store, worker, offset, area="bundle"):
    with store.ledger.unit_of_work(attempt_id=worker["attempt_id"]) as work:
        task, attempt = store._authorize(work, worker, stage=True)
        payload = attempt["envelope"]["payload"]
        if payload.get("schema") != OBJECT_SCHEMA:
            raise AttemptFenced("Attempt has no frozen object input")
        if (payload.get("prepared_generation") and attempt["envelope"]["handler"] != "generation.freeze"
                and area in {"model", "source-package"}):
            raise AttemptFenced("Execution reads its published inputs from the read-only cache")
        identities = {"bundle": {"ref": payload["artifact_ref"], "sha256": payload["artifact_manifest_sha256"]},
                      "model": payload.get("model_inputs"), "source-package": payload.get("source_inputs")}
        identity = identities.get(area)
        if not identity:
            raise AttemptFenced("Attempt has no frozen input for the requested area")
        manifest = store.resolve(task["project_id"], identity["ref"])
        if manifest["sha256"] != identity["sha256"]:
            raise AttemptFenced("Frozen input revision no longer matches the task")
        ttl = min(
            store.ticket_seconds,
            store.db.execute(
                """SELECT floor(extract(epoch FROM
            least(t.startup_deadline_at,p.eligible_until)-clock_timestamp()))::int
            FROM tasks t JOIN observed_pods p ON t.current_attempt_id=p.attempt_id
            WHERE t.id=%s AND p.pod_uid=%s""",
                (task["id"], worker["pod_uid"]),
            ).fetchone()[0],
        )
        if ttl < 1:
            from ..models import ObservationPending

            raise ObservationPending("POD_NOT_VERIFIED")
    files = manifest["files"]
    if offset > len(files):
        raise ValueError("Input page is outside the frozen manifest")
    rows = []
    for item in files[offset : offset + 32]:
        ticket = store.objects.ticket(
            "get_object", item["object_key"], ttl, audience="worker", VersionId=item["version_id"]
        )
        rows.append({**{k: item[k] for k in ("path", "size_bytes", "sha256", "version_id")}, "url": ticket})
    return {
        "accepted": True,
        "ref": identity["ref"],
        "manifest_sha256": manifest["sha256"],
        "files": rows,
        "file_count": len(files),
        "next_offset": offset + len(rows) if offset + len(rows) < len(files) else None,
    }


def mount_worker_artifacts(app, provider):
    prefix = "/internal/v1/attempts/{attempt_id}"

    def authority():
        store = provider()
        if store is None:
            raise HTTPException(503, "Versioned artifact storage is unavailable")
        return store

    @app.post(prefix + "/stage-inputs")
    def stage(attempt_id: str, body: InputPage, authorization: str | None = Header(default=None)):
        worker = {"attempt_id": attempt_id, **identity(body, authorization)}
        return invoke(stage_inputs, authority(), worker, body.offset, body.area, internal=True)

    @app.post(prefix + "/open-upload")
    def open_upload(attempt_id: str, body: Plan, authorization: str | None = Header(default=None)):
        worker = {"attempt_id": attempt_id, **identity(body, authorization)}
        return {
            "accepted": True,
            **invoke(
                authority().open_upload,
                "default",
                "worker:" + attempt_id,
                "output",
                [v.model_dump() for v in body.files],
                provenance_kind="ATTEMPT",
                worker=worker,
                internal=True,
            ),
        }

    @app.post(prefix + "/transfer")
    def transfer(attempt_id: str, body: Transfer, authorization: str | None = Header(default=None)):
        worker = {"attempt_id": attempt_id, **identity(body, authorization)}
        store = authority()
        args = (str(body.upload_id), "default", "worker:" + attempt_id)
        if body.action == "seal":
            value = invoke(store.seal, *args, worker=worker, internal=True)
            manifest = invoke(store.resolve, "default", value["ref"], candidate=attempt_id, internal=True)
            return {"accepted": True, **value, "artifact_manifest_sha256": manifest["sha256"]}
        if not body.path:
            raise HTTPException(422, "Missing declared upload path")
        args = (*args, body.path)
        transfers = Transfers(store)
        if body.action == "confirm":
            result = invoke(store.confirm, *args, body.version_id, worker=worker, internal=True)
        elif body.action == "ticket":
            result = invoke(transfers.ticket, *args, part=body.part, worker=worker, internal=True)
        elif body.action == "progress":
            result = invoke(transfers.progress, *args, worker=worker, internal=True)
        else:
            result = invoke(transfers.complete, *args, worker=worker, internal=True)
        return {"accepted": True, **result}
