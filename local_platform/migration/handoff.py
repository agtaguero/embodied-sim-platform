"""Bind the cutover to one PostgreSQL instance and one explicitly hydrated file root."""

import json
import os
from uuid import UUID, uuid4

from local_platform.persistence.freeze import FROZEN_SCHEMA, MARKER, legacy_ownership, ordinary_path
from local_platform.persistence.freeze import publish_owned, require_legacy_source
from .files import recheck_inventory
from .materialize import check_hydrated_files, require_files, require_instance
from .snapshot import encoded, read_manifest, verify_frozen_state


def publish(path, value, verify):
    # Only the source freeze is an update. Tickets and target bindings are first-writer-only.
    publish_owned(path.name, encoded(value), verify, update_freeze=path.name == MARKER)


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


def prepare_activation(stack, source, current_files, source_id, digest, instance, artifacts, *, vault):
    """Persist the choice before committing ACTIVE. Retries must see the same directory nonce."""
    if not source or not current_files or not instance or not digest:
        raise ValueError("A migrated database requires its frozen source and hydrated file root")
    if not vault:
        raise ValueError("A migrated database requires its original snapshot vault")
    origin = ordinary_path(source, strict=True)
    files = ordinary_path(current_files, strict=True)
    vault = ordinary_path(vault, strict=True)
    if (origin == files or origin in files.parents or files in origin.parents
            or any(vault == p or vault in p.parents or p in vault.parents for p in (origin, files))):
        raise ValueError("Activation needs separate source and target roots and a separate vault")
    verify_source = stack.enter_context(legacy_ownership(origin))
    verify_target = stack.enter_context(legacy_ownership(files))
    frozen = frozen_source(origin, source_id, digest, instance)
    manifest = read_manifest(vault)
    if (manifest["source_id"], manifest["sha256"]) != (source_id, digest):
        raise ValueError("Activation vault differs from the verified database snapshot")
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
    checked = check_hydrated_files(files, manifest, artifacts)
    require_legacy_source(origin)
    verify_frozen_state(origin, manifest)
    recheck_inventory(files, checked)
    verify_source()
    verify_target()
    require_files(files, manifest)
    if (frozen_source(origin, source_id, digest, instance) != frozen
            or os.path.lexists(files / MARKER) or os.path.lexists(files / "platform.sqlite3")
            or os.path.lexists(ticket) != has_ticket or has_ticket and read_claim(ticket) != target
            or "target" not in frozen and os.path.lexists(binding)):
        raise ValueError("Source or target selection changed before activation")

    def verify_choice(expected):
        directory = verify_source()
        verify_target()
        if frozen_source(origin, source_id, digest, instance) != expected or read_claim(ticket) != target:
            raise ValueError("Migration selection changed during activation")
        return directory

    selected = {**frozen, "target": target}
    if "target" not in frozen:
        if has_ticket:
            os.fsync(verify_target())
        else:
            publish(ticket, target, verify_target)
        publish(origin / MARKER, selected, lambda: verify_choice(frozen))
    else:
        os.fsync(verify_source())
    if not os.path.lexists(binding):
        publish(binding, {"schema": "sim-platform-database-root.v1", "instance_id": instance}, verify_target)
    os.fsync(verify_target())
    verify_choice(selected)
    require_files(files, manifest)
    require_instance(files, instance)
    if os.path.lexists(files / MARKER) or os.path.lexists(files / "platform.sqlite3"):
        raise ValueError("Cannot promote a frozen or legacy file root")
    verify_source()
    verify_target()
