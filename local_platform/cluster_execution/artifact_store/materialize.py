"""Read an exact object revision into an ordinary private directory."""

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import shutil
import tempfile
from typing import BinaryIO, ContextManager

from local_platform.cluster_execution.artifacts import file_identity, ordinary, relative
from .storage import MIB
from .transfers import Transfers


@dataclass(frozen=True)
class StreamInput:
    """Controller-only input. Validate bytes at EOF and bindings after sealing."""

    size_bytes: int
    sha256: str
    open: Callable[[], ContextManager[BinaryIO]]
    check_bindings: Callable[[], None]


def input_identity(source):
    if isinstance(source, StreamInput):
        return {"size_bytes": source.size_bytes, "sha256": source.sha256}
    if isinstance(source, bytes):
        return {"size_bytes": len(source), "sha256": hashlib.sha256(source).hexdigest()}
    return file_identity(Path(source))


def import_files(store, project, actor, key, sources, *, metadata, kind="IMPORT", previous_ref=None):
    files = []
    for name, source in sources.items():
        relative(name)
        files.append({"path": name, **input_identity(source)})
    session = store.open_upload(
        project, actor, key, files, metadata=metadata, provenance_kind=kind, previous_ref=previous_ref
    )
    transfers = None if session["state"] == "COMMITTED" else Transfers(store, controller=True)
    checks = set()
    for file in files:
        source = sources[file["path"]]
        if isinstance(source, StreamInput):
            checks.add(source.check_bindings)
            reader = source.open()
        elif transfers is None:
            continue
        else:
            reader = io.BytesIO(source) if isinstance(source, bytes) else Path(source).open("rb")
        with reader as stream:
            if transfers is not None:
                transfers.put_stream(session["upload_id"], project, actor, file["path"], stream)
            if isinstance(source, StreamInput):
                # A committed inventory or resumed upload can skip entire members.
                # Require the exact source to pass its EOF check even then.
                while stream.read(MIB):
                    pass
    receipt = session if transfers is None else store.seal(session["upload_id"], project, actor)
    # Sealing can take a full read of the uploaded revision. Check each
    # retained source group once, after that read and before task admission.
    for check in checks:
        check()
    return receipt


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
