"""Read an exact object revision into an ordinary private directory."""

import hashlib
import io
import os
from pathlib import Path
import shutil
import tempfile

from local_platform.cluster_execution.artifacts import (
    file_identity, file_stamp, measure_file, open_stable_file, ordinary, relative,
)
from .transfers import Transfers


class ImportSource:
    """A single operation's measured input. Never accept a caller-supplied digest."""

    def __init__(self, source):
        if isinstance(source, bytes):
            self._data = source
            self._stamp = None
            self._identity = {"size_bytes": len(source), "sha256": hashlib.sha256(source).hexdigest()}
        else:
            self._data = Path(source).absolute()
            self._identity, self._stamp = measure_file(self._data)

    @property
    def identity(self):
        if self._stamp is not None and file_stamp(self._data) != self._stamp:
            raise ValueError("Artifact changed after verification")
        return dict(self._identity)

    def open(self):
        if self._stamp is None:
            return io.BytesIO(self._data)
        return open_stable_file(self._data, self._stamp)


def import_files(store, project, actor, key, sources, *, metadata, kind="IMPORT", previous_ref=None):
    prepared = {}
    for name, source in sources.items():
        relative(name)
        prepared[name] = source if isinstance(source, ImportSource) else ImportSource(source)
    files = [{"path": name, **source.identity} for name, source in prepared.items()]
    session = store.open_upload(
        project, actor, key, files, metadata=metadata, provenance_kind=kind, previous_ref=previous_ref
    )
    if session["state"] == "COMMITTED":
        return session
    transfers = Transfers(store, controller=True)
    for file in files:
        with prepared[file["path"]].open() as stream:
            transfers.put_stream(session["upload_id"], project, actor, file["path"], stream)
    return store.seal(session["upload_id"], project, actor)


def verify_tree(directory, files):
    root = ordinary(directory, ".")
    expected = {r["path"]: r for r in files}
    actual = set()
    for entry in root.rglob("*"):
        if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
            raise ValueError("Materialized artifact contains a nonordinary entry")
        if entry.is_file():
            name = entry.relative_to(root).as_posix()
            if name not in expected or file_identity(entry) != {k: expected[name][k] for k in ("size_bytes", "sha256")}:
                raise ValueError("Materialized artifact differs from its frozen file inventory")
            actual.add(name)
    if actual != set(expected):
        raise ValueError("Materialized artifact is missing a required file")


def materialize(store, project, ref, destination, *, candidate=None, staging_parent=None):
    manifest = store.resolve(project, ref, candidate=candidate)
    destination = Path(destination).absolute()
    if destination.is_symlink():
        raise ValueError("Materialization destination cannot be a symlink")
    if destination.exists():
        verify_tree(destination, manifest["files"])
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".materialize-", dir=staging_parent or destination.parent))
    try:
        for row in manifest["files"]:
            target = ordinary(temporary, row["path"], exists=False)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                store.objects.exact(
                    row["object_key"], row["version_id"], row["size_bytes"], row["sha256"], output=stream
                )
                stream.flush()
                os.fsync(stream.fileno())
        try:
            temporary.rename(destination)
        except OSError:
            if not destination.is_dir() or destination.is_symlink():
                raise
            verify_tree(destination, manifest["files"])
        return destination
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
