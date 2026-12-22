"""Content inventory and verified materialization for a private, offline migration."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile


from local_platform.persistence.file_paths import FILE_ROOTS, private_file
from local_platform.persistence.freeze import ordinary_path, unclosed_files

DOCUMENT_DIRS = {"plans", "jobs", "keys", "dataset-bindings", "dataset-deletions"}
DOCUMENT_NAMES = {"source-families.json", "source-family-aliases.json", "archived-plans.json", "dataset-pins.json"}
VALIDATION_ROOTS = ("generation/native-validations", "generation/native-validation-records")


def publish_new(staged, destination):
    """Publish a file or tree on Linux without replacing even an empty concurrent directory."""
    # Checking existence and then calling rename leaves a race for long-running restores.
    # The host utility and the control image both target Linux. Fail closed elsewhere.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, "Atomic migration publication requires renameat2")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    src, dst = os.fsencode(staged), os.fsencode(destination)
    if b"\x00" in src or b"\x00" in dst:
        raise ValueError("Invalid migration path")
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, src, at_fdcwd, dst, no_replace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(destination))


def generation_document(path):
    parts = Path(path).parts
    return (
        len(parts) == 3 and parts[0] == "generation" and parts[1] in DOCUMENT_DIRS and parts[2].endswith(".json")
    ) or (len(parts) == 2 and parts[0] == "generation" and parts[1] in DOCUMENT_NAMES)


def object_path(vault, digest):
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Invalid content digest")
    objects = vault / "objects"
    prefix = objects / digest[:2]
    if objects.is_symlink() or prefix.is_symlink():
        raise ValueError("Snapshot object directory is not ordinary")
    return prefix / digest[2:]


def _walk_error(error):
    raise error


def walk_sources(root):
    yield from _walk_sources(root, FILE_ROOTS)


def _walk_sources(root, artifact_roots):
    ordinary_path(root)
    directories = [(root / p, "artifact") for p in artifact_roots]
    directories.extend((root / "generation" / p, "document") for p in sorted(DOCUMENT_DIRS))
    for folder, kind in directories:
        if folder.parent != root and folder.parent.is_symlink():
            raise ValueError("Migration source directory is not ordinary: " + str(folder.parent.relative_to(root)))
        try:
            mode = folder.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode):
            raise ValueError("Migration source directory is not ordinary: " + str(folder.relative_to(root)))
        for base, subdirs, files in os.walk(folder, followlinks=False, onerror=_walk_error):
            base = Path(base)
            subdirs[:] = sorted(s for s in subdirs if not s.startswith(".") and not private_file(s))
            if "lost+found" in subdirs and base.is_mount() and not (base / "lost+found").is_symlink():
                subdirs.remove("lost+found")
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
        if ordinary_path(path).exists():
            yield path, "document"


class SourceChanged(ValueError):
    """An in-flight transfer cannot rely on this measured input anymore."""


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def recheck_files(members, checked):
    """Compare the final path set and identities without opening payloads again."""
    count = 0
    for path, key in members:
        if key not in checked or file_stamp(path.lstat()) != checked[key]:
            raise ValueError("File set changed before publication: " + key)
        count += 1
    if count != len(checked):
        raise ValueError("File count changed before publication")


def recheck_inventory(root, checked, *, sources=walk_sources):
    """Revisit the same file population after slow checks, without rereading the payloads."""
    recheck_files(((path, path.relative_to(root).as_posix()) for path, _ in sources(root)), checked)


def copy_stamp(path, digest, info):
    """A checked copy is reusable only at this path, for these bytes and this inode."""
    return sha256(json.dumps((path, digest, file_stamp(info))).encode()).hexdigest()


@contextmanager
def regular_stream(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Migration requires ordinary files")
        yield stream, before


@contextmanager
def measured_stream(path, sink=None):
    """Hash a regular file, optionally copying it. Keep the same descriptor for transfer."""
    with regular_stream(path) as (stream, before):
        fd = stream.fileno()
        digest = sha256()
        count = 0
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            count += len(chunk)
            if sink is not None:
                sink.write(chunk)
        if count != before.st_size or file_stamp(before) != file_stamp(os.fstat(fd)):
            raise ValueError("A file changed during migration")
        if file_stamp(before) != file_stamp(os.lstat(path)):
            raise ValueError("A path changed during migration")
        try:
            yield stream, (digest.hexdigest(), count)
        finally:
            # A failed transfer may already have persisted a part. Check the same descriptor
            # even when the caller exits on an interrupted upload.
            try:
                current = os.lstat(path)
            except (FileNotFoundError, NotADirectoryError) as exc:
                raise SourceChanged("A path changed before migration completed") from exc
            if file_stamp(before) != file_stamp(os.fstat(fd)) or file_stamp(before) != file_stamp(current):
                raise SourceChanged("A file changed before migration completed")


def stream_digest(path, sink=None):
    with measured_stream(path, sink) as (_, identity):
        return identity


def _record_paths(root):
    # Do not descend into output datasets, recordings or model directories.
    for path, kind in _walk_sources(root, VALIDATION_ROOTS):
        if kind == "document" or path.name.endswith(".json"):
            yield path, kind
    for path in ordinary_path(root / "capture").glob("cap-*/session.json"):
        if not private_file(path.parent.name):
            yield ordinary_path(path), "artifact"


def verify_frozen_records(root, entries):
    """Check the closed file-backed state before publishing a vault or reopening the original writer."""
    prefixes = tuple(folder + "/" for folder in VALIDATION_ROOTS)
    expected = {}
    for row in entries:
        key = row["path"]
        if (row["kind"] == "document" or key.startswith(prefixes) and key.endswith(".json")
                or key.startswith("capture/cap-") and key.endswith("/session.json") and key.count("/") == 2):
            if key in expected:
                raise ValueError("Duplicate frozen record: " + key)
            expected[key] = row

    stamps = {}
    for path, kind in _record_paths(root):
        key = path.relative_to(root).as_posix()
        row = expected.pop(key, None)
        if not row or kind != row["kind"] or path.lstat().st_size != row["bytes"]:
            raise ValueError("Unexpected or resized frozen record: " + key)
        with measured_stream(path) as (stream, measured):
            if measured != (row["sha256"], row["bytes"]):
                raise ValueError("Frozen record differs from the snapshot: " + key)
            stamps[key] = file_stamp(os.fstat(stream.fileno()))
    if expected:
        raise ValueError("Missing frozen record: " + min(expected))
    # Process ownership files are local and excluded from the vault. Check their state separately.
    if unclosed_files(root):
        raise ValueError("Frozen source has unfinished file-backed work")
    if stamps != {path.relative_to(root).as_posix(): file_stamp(path.lstat()) for path, _ in _record_paths(root)}:
        raise ValueError("Frozen record replaced during readback")
    return stamps


def inventory(root, vault, *, sources=walk_sources):
    """Return the portable records and the source identities for this capture only."""
    files, checked = [], {}
    vault.mkdir(parents=True, exist_ok=True, mode=0o700)
    for source, kind in sources(root):
        key = source.relative_to(root).as_posix()
        with tempfile.NamedTemporaryFile(dir=vault, delete=False) as blob:
            tmp = Path(blob.name)
            try:
                with measured_stream(source, blob) as (stream, (digest, size)):
                    checked[key] = file_stamp(os.fstat(stream.fileno()))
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
    return sorted(files, key=lambda v: v["path"]), checked


def hydrate(vault, root, records, *, stamps=None):
    vault = ordinary_path(vault)
    root = ordinary_path(root)
    for record in records:
        key = Path(record["path"])
        if key.is_absolute() or ".." in key.parts or not key.parts or private_file(key.name):
            raise ValueError("Invalid snapshot member")
        path = root / key
        if path.parent.resolve() != path.parent or path.is_symlink():
            raise ValueError("Destination must stay inside the isolated restore root")
        path.parent.mkdir(parents=True, exist_ok=True)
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
            if stamps is not None:
                # Unlinking the temporary name updates ctime. Stamp the actual writer,
                # never a path reopened after the private staging root is published.
                stamps[record["path"]] = copy_stamp(record["path"], record["sha256"], os.fstat(output.fileno()))
