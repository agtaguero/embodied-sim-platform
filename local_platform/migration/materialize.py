"""Bind an isolated control data directory to checked object bytes and a source identity."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from local_platform.persistence.freeze import MARKER, ordinary_path
from .files import copy_stamp, file_stamp, measured_stream, regular_stream, walk_sources
from .snapshot import read_manifest, verify_snapshot, write_document

BINDING = "migration-file-source.json"
STAMPS = ".migration-file-stamps.json"


def binding(manifest):
    return {
        "schema": "sim-platform-file-source.v1",
        "source_id": manifest["source_id"],
        "snapshot_sha256": manifest["sha256"],
    }


def require_files(root, manifest):
    root = Path(root)
    marker = root / BINDING
    if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_bytes()) != binding(manifest):
        raise ValueError("The file root is not bound to this verified migration source")


def materialize(vault, destination):
    vault = ordinary_path(vault, strict=True)
    destination = Path(destination).absolute()
    if (
        destination.resolve() != destination
        or destination == vault
        or vault in destination.parents
        or destination in vault.parents
    ):
        raise ValueError("Materialization requires a separate ordinary directory")
    manifest = read_manifest(vault)
    if destination.exists():
        verify_snapshot(vault, manifest)
        require_files(destination, manifest)
        # Once active, local bytes can be legitimately replaced or deleted.
        # Preserve them; only the original offline handoff can create this binding.
        return binding(manifest)
    with TemporaryDirectory(dir=destination.parent, prefix=".migration-files-") as scratch:
        staged = Path(scratch) / "root"
        stamps = verify_snapshot(vault, manifest, stage_artifacts=staged)
        write_document(staged / BINDING, binding(manifest))
        if stamps:
            # Capture this filesystem's clock after copying but before exposing the root.
            # An update on the same timestamp tick may otherwise preserve the entire stamp.
            write_document(staged / STAMPS, {"source": binding(manifest), "files": stamps,
                                             "bound_ctime_ns": (staged / BINDING).lstat().st_ctime_ns})
        staged.rename(destination)
    return binding(manifest)


def _copy_stamps(root, manifest, expected):
    # This is only a private optimization. Missing/obsolete receipts require a full readback.
    path = root / STAMPS
    owner = root.lstat()
    if owner.st_uid != os.geteuid() or owner.st_mode & 0o077 or path.is_symlink():
        return {}
    try:
        with regular_stream(path) as (stream, info):
            if info.st_nlink != 1 or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return {}
            # The encoded receipt contains one key and one digest per hydrated file. Even an
            # escaped supplementary Unicode character needs at most twelve JSON bytes.
            limit = 1024 + 80 * len(expected) + 12 * sum(map(len, expected))
            if info.st_size > limit:
                return {}
            raw = stream.read(info.st_size + 1)
            if len(raw) != info.st_size:
                return {}
            receipt = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    if (not isinstance(receipt, dict) or receipt.get("source") != binding(manifest)
            or receipt.get("bound_ctime_ns") != (root / BINDING).lstat().st_ctime_ns):
        return {}
    return receipt if isinstance(receipt.get("files"), dict) else {}


def check_hydrated_files(root, manifest, artifacts):
    """A joint recovery has no hydration receipt. Record exactly the bytes verified under the lock."""
    expected, checked = {}, {}
    for key, digest, size in artifacts:
        if key in expected:
            raise ValueError("Duplicate hydrated artifact: " + key)
        expected[key] = (digest, size)
    # The database and PVC could both be missing the same entry.
    if manifest is not None and expected != {
        item["path"]: (item["sha256"], item["bytes"]) for item in manifest["files"] if item["kind"] == "artifact"
    }:
        raise ValueError("Target artifact catalogue differs from the activation vault")
    receipt = _copy_stamps(root, manifest, expected) if manifest is not None else {}
    for path, kind in walk_sources(root):
        key = path.relative_to(root).as_posix()
        if kind != "artifact" or key not in expected:
            raise ValueError("Unexpected hydrated artifact: " + key)
        digest, size = expected.pop(key)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size:
            raise ValueError("Invalid hydrated artifact: " + key)
        if (receipt and info.st_ctime_ns < receipt["bound_ctime_ns"]
                and receipt["files"].get(key) == copy_stamp(key, digest, info)):
            checked[key] = file_stamp(info)
            continue
        with measured_stream(path) as (stream, measured):
            stamp = file_stamp(os.fstat(stream.fileno()))
            if stamp != file_stamp(info) or measured != (digest, size):
                raise ValueError("Changed hydrated artifact: " + key)
            checked[key] = stamp
    if expected:
        raise ValueError("Missing hydrated artifact: " + next(iter(expected)))
    return checked


def recheck_hydrated_files(root, checked):
    """Revisit metadata after slow remote checks, without a second payload read."""
    count = 0
    for path, kind in walk_sources(root):
        key = path.relative_to(root).as_posix()
        if kind != "artifact" or file_stamp(path.lstat()) != checked.get(key):
            raise ValueError("Restored file set changed before admission: " + key)
        count += 1
    if count != len(checked):
        raise ValueError("Missing restored file before admission")


def require_instance(root, instance):
    marker = Path(root) / "database-authority.json"
    expected = {"schema": "sim-platform-database-root.v1", "instance_id": instance}
    if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_bytes()) != expected:
        raise ValueError("The active file root belongs to another database authority")


def check_file_root(files, instance, source, digest):
    """Check both handoff markers under the file lock, without adopting or repairing the root."""
    require_instance(files, instance)
    if os.path.lexists(files / MARKER):
        raise ValueError("The PostgreSQL file root is frozen for legacy migration")
    if source is None and digest is None:
        if os.path.lexists(files / BINDING) or os.path.lexists(files / "platform.sqlite3"):
            raise ValueError("An empty PostgreSQL authority cannot adopt a legacy file root")
        return
    if not source or not digest:
        raise ValueError("Expected a complete migration source identity")
    require_files(files, {"source_id": source, "sha256": digest})
