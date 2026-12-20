"""Bind the cutover to one PostgreSQL instance and one explicitly hydrated file root."""

import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from local_platform.persistence.freeze import FROZEN_SCHEMA, MARKER, legacy_ownership, sync_directory
from .materialize import check_hydrated_files, require_files, require_instance
from .snapshot import write_document


def publish(path, value):
    write_document(path, value)
    sync_directory(path.parent)


def read_claim(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected an ordinary migration handoff marker")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Invalid migration handoff marker")
    return value


def frozen_source(root, source_id, digest, instance):
    value = read_claim(root / MARKER)
    if value.get("source_id") != source_id:
        raise ValueError("Frozen source and vault identities differ")
    if value.get("schema") != FROZEN_SCHEMA or set(value) - {"schema", "source_id", "target"}:
        raise ValueError("Unrecognized or legacy freeze marker requires offline authority reconciliation")
    if "target" in value:
        expected = {"snapshot_sha256": digest, "instance_id": instance}
        target = value["target"]
        if (not isinstance(target, dict) or set(target) != {*expected, "file_id"}
                or any(target[k] != v for k, v in expected.items())
                or str(UUID(str(target["file_id"]))) != target["file_id"]):
            raise ValueError("Frozen source is bound to another target or snapshot")
    return value


def prepare_activation(stack, source, current_files, source_id, digest, instance, artifacts):
    """Persist the choice before committing ACTIVE. Retries must see the same directory nonce."""
    if not source or not current_files or not instance or not digest:
        raise ValueError("A migrated database requires its frozen source and hydrated file root")
    origin = Path(source).resolve(strict=True)
    files = Path(current_files).resolve(strict=True)
    if origin == files or origin in files.parents or files in origin.parents:
        raise ValueError("Activation needs separate source and target roots")
    stack.enter_context(legacy_ownership(origin))
    stack.enter_context(legacy_ownership(files))
    frozen = frozen_source(origin, source_id, digest, instance)
    manifest = {"source_id": source_id, "sha256": digest}
    require_files(files, manifest)
    if os.path.lexists(files / MARKER) or os.path.lexists(files / "platform.sqlite3"):
        raise ValueError("Cannot promote a frozen or legacy file root")
    binding = files / "database-authority.json"
    ticket = files / "migration-handoff.json"
    target = frozen.get("target")
    has_ticket = os.path.lexists(ticket)
    if target is None:
        if os.path.lexists(binding):
            raise ValueError("Cannot adopt a previously bound file root")
        target = {"snapshot_sha256": digest, "instance_id": instance, "file_id": str(uuid4())}
        if has_ticket:
            # An interrupted write can leave a local ticket before the frozen source records it.
            previous = read_claim(ticket)
            target["file_id"] = str(UUID(str(previous.get("file_id"))))
            if previous != target:
                raise ValueError("File root was prepared for a different handoff")
    elif not has_ticket or read_claim(ticket) != target:
        raise ValueError("Retry activation with the originally selected file root")
    # Reject an incompatible handoff before any legacy copy needs a full byte readback.
    check_hydrated_files(files, manifest, artifacts)
    if "target" not in frozen:
        if has_ticket:
            sync_directory(files)
        else:
            publish(ticket, target)
        publish(origin / MARKER, {**frozen, "target": target})
    else:
        sync_directory(origin)
    if not os.path.lexists(binding):
        publish(binding, {"schema": "sim-platform-database-root.v1", "instance_id": instance})
    require_instance(files, instance)
    sync_directory(files)
