"""Bind an isolated control data directory to checked object bytes and a source identity."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import hydrate
from .snapshot import read_manifest, verify_snapshot, write_document

BINDING = "migration-file-source.json"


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
    vault = Path(vault).resolve(strict=True)
    destination = Path(destination).absolute()
    if (
        destination.resolve() != destination
        or destination == vault
        or vault in destination.parents
        or destination in vault.parents
    ):
        raise ValueError("Materialization requires a separate ordinary directory")
    manifest = read_manifest(vault)
    verify_snapshot(vault, manifest)
    if destination.exists():
        require_files(destination, manifest)
        # Once active, local bytes can be legitimately replaced or deleted.
        # Preserve them; only the original offline handoff can create this binding.
        return binding(manifest)
    with TemporaryDirectory(dir=destination.parent, prefix=".migration-files-") as scratch:
        staged = Path(scratch) / "root"
        staged.mkdir(mode=0o700)
        hydrate(vault, staged, (r for r in manifest["files"] if r["kind"] == "artifact"))
        write_document(staged / BINDING, binding(manifest))
        staged.rename(destination)
    return binding(manifest)


def require_instance(root, instance):
    marker = Path(root) / "database-authority.json"
    expected = {"schema": "sim-platform-database-root.v1", "instance_id": instance}
    if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_bytes()) != expected:
        raise ValueError("The active file root belongs to another database authority")
