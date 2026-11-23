"""Content inventory and verified materialization for a private, offline migration."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat
import tempfile


FILE_ROOTS = (
    "runs",
    "datasets",
    "models",
    "protocol-executions",
    "comparison-reports",
    "resources/blobs",
    "resource-execution",
    "asset-inspections",
    "scene-compositions",
    "composed-tasks",
    "resource-evaluation-inputs",
    "model-generation",
    "generation/outputs",
    "generation/native-validations",
    "generation/native-validation-records",
    "generation/exports",
    "data-asset-compositions",
    "official-acquisitions",
    "cluster-model-qualifications",
    "cluster-external-models",
    "capture",
)
DOCUMENT_DIRS = {"plans", "jobs", "keys", "dataset-bindings", "dataset-deletions"}
DOCUMENT_NAMES = {"source-families.json", "source-family-aliases.json", "archived-plans.json", "dataset-pins.json"}


def generation_document(path):
    parts = Path(path).parts
    return (
        len(parts) == 3 and parts[0] == "generation" and parts[1] in DOCUMENT_DIRS and parts[2].endswith(".json")
    ) or (len(parts) == 2 and parts[0] == "generation" and parts[1] in DOCUMENT_NAMES)


def object_path(vault, digest):
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Invalid content digest")
    return vault / "objects" / digest[:2] / digest[2:]


def private_file(name):
    name = name.lower()
    return (
        any(
            word in name
            for word in ("credential", "bearer-token", "auth-token", "access-token", "auth_token", "worker-token")
        )
        or name in {"token", "secret", ".env", "process-registry.json", "processes.json"}
        or name.endswith(("-private.json", "_private.json", ".key", ".pem", ".lock", ".pid"))
    )


def walk_sources(root):
    directories = [(root / p, "artifact") for p in FILE_ROOTS]
    directories.extend((root / "generation" / p, "document") for p in sorted(DOCUMENT_DIRS))
    for folder, kind in directories:
        if not folder.exists():
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Migration source directory is not ordinary: " + str(folder.relative_to(root)))
        for base, subdirs, files in os.walk(folder, followlinks=False):
            base = Path(base)
            subdirs[:] = sorted(s for s in subdirs if not s.startswith(".") and not private_file(s))
            for subdir in subdirs:
                if (base / subdir).is_symlink():
                    raise ValueError("Artifact directory is a symlink: " + str((base / subdir).relative_to(root)))
            for name in sorted(files):
                path = base / name
                if name.startswith(".") or private_file(name):
                    continue
                if kind == "document" and not generation_document(path.relative_to(root)):
                    raise ValueError("Unrecognized generation document: " + str(path.relative_to(root)))
                yield path, kind
    for name in sorted(DOCUMENT_NAMES):
        path = root / "generation" / name
        if path.exists():
            yield path, "document"


def stream_digest(path, sink=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Migration requires ordinary files")
        digest = sha256()
        count = 0
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            count += len(chunk)
            if sink is not None:
                sink.write(chunk)
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (count, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("A file changed during migration")
        return digest.hexdigest(), count


def inventory(root, vault):
    files = []
    vault.mkdir(parents=True, exist_ok=True, mode=0o700)
    for source, kind in walk_sources(root):
        key = source.relative_to(root).as_posix()
        with tempfile.NamedTemporaryFile(dir=vault, delete=False) as blob:
            tmp = Path(blob.name)
            try:
                digest, size = stream_digest(source, blob)
                blob.flush()
                os.fsync(blob.fileno())
                target = object_path(vault, digest)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    os.link(tmp, target)
                except FileExistsError:
                    if stream_digest(target) != (digest, size):
                        raise ValueError("An existing snapshot object failed content verification")
            finally:
                tmp.unlink(missing_ok=True)
        files.append({"path": key, "kind": kind, "sha256": digest, "bytes": size})
    return sorted(files, key=lambda v: v["path"])


def hydrate(vault, root, records):
    root = Path(root).resolve()
    for record in records:
        key = Path(record["path"])
        if key.is_absolute() or ".." in key.parts or not key.parts or private_file(key.name):
            raise ValueError("Invalid snapshot member")
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.resolve() != path.parent or path.is_symlink():
            raise ValueError("Destination must stay inside the isolated restore root")
        expected = (record["sha256"], record["bytes"])
        if path.exists():
            if stream_digest(path) != expected:
                raise ValueError("Existing restore content conflicts with the snapshot")
            continue
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            tmp = Path(output.name)
            try:
                if stream_digest(object_path(vault, record["sha256"]), output) != expected:
                    raise ValueError("Snapshot object changed before restore")
                output.flush()
                os.fsync(output.fileno())
                os.link(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
