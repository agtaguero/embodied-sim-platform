"""Immutable, durable JSON evidence for an exclusively owned episode directory.

References contain portable relative paths and byte identities, never executable
objects. A caller must commit references to its ledger only after these methods
return. An unfinished trajectory remains an unreferenced partial file; this
module neither adopts partial files nor removes historical evidence. The runner
owns the root lease; hostile concurrent directory replacement is out of scope.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import uuid


MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_TRAJECTORY_BYTES = 64 * 1024 * 1024
MAX_RECORD_BYTES = 1024 * 1024  # Includes the terminating newline.
MAX_PATH_BYTES = 1024
MAX_PATH_DEPTH = 32
_TEMP_PREFIX = ".robocasa-tmp-"
_BLOCK_BYTES = 64 * 1024


class ArtifactError(ValueError):
    """Unsafe path, malformed JSON/reference, or changed evidence bytes."""


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ArtifactError("Artifact path must be an exact relative POSIX path")
    try:
        length = len(value.encode("utf-8"))
        parts = value.split("/")
        invalid = (length > MAX_PATH_BYTES or len(parts) > MAX_PATH_DEPTH
                   or any(ord(c) < 32 or ord(c) == 127 for c in value)
                   or any(part in {"", ".", ".."} or part.startswith(_TEMP_PREFIX)
                          or len(part.encode("utf-8")) > 255 for part in parts))
    except UnicodeError as exc:
        raise ArtifactError("Artifact path must be valid UTF-8") from exc
    if invalid:
        raise ArtifactError("Artifact path is unsafe or exceeds path limits")
    return parts


def _validate_json(value, ancestors):
    kind = type(value)
    if value is None or kind in (str, bool, int):
        return
    if kind is float:
        if not math.isfinite(value):
            raise ArtifactError("JSON numbers must be finite")
        return
    if kind not in (list, dict):
        raise ArtifactError("Evidence requires ordinary JSON values")
    if id(value) in ancestors:
        raise ArtifactError("JSON cannot contain circular references")
    ancestors.add(id(value))
    try:
        if kind is dict:
            if any(type(key) is not str for key in value):
                raise ArtifactError("JSON object keys must be strings")
            children = value.values()
        else:
            children = value
        for child in children:
            _validate_json(child, ancestors)
    finally:
        ancestors.remove(id(value))


def _encode(value, limit):
    try:
        _validate_json(value, set())
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ArtifactError("Evidence must be finite ordinary UTF-8 JSON") from exc
    if len(encoded) > limit:
        raise ArtifactError("JSON evidence exceeds its byte limit")
    return encoded


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ArtifactError("Duplicate JSON object key")
        value[key] = item
    return value


def _constant(value):
    raise ArtifactError(f"Non-finite JSON constant: {value}")


def _decode(raw, limit):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                           parse_constant=_constant)
        if _encode(value, limit) != raw:
            raise ArtifactError("Evidence JSON is not canonical")
        return value
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ArtifactError("Invalid canonical JSON evidence") from exc


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _directory(path, *, create):
    """Check every component instead of resolving away evidence of symlinks."""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        parent, current = current, current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not create:
                raise ArtifactError("Artifact parent directory does not exist") from None
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
            else:
                _sync_directory(parent)
            info = current.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ArtifactError("Artifact directories must be real directories, without symlinks")


def _reference(path, sha256, size_bytes):
    return {"path": path, "sha256": sha256, "size_bytes": size_bytes}


class EpisodeArtifacts:
    """Store immutable ordinary JSON and append-only JSONL evidence."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        if ".." in self.root.parts:
            raise ArtifactError("Artifact root cannot contain parent traversal")
        _directory(self.root, create=True)

    def _path(self, relative, *, create=False):
        parts = _relative(relative)
        path = self.root.joinpath(*parts)
        _directory(path.parent, create=create)
        return path

    def _new_path(self, relative):
        path = self._path(relative, create=True)
        try:
            path.lstat()
        except FileNotFoundError:
            return path
        raise ArtifactError("Artifact already exists; overwriting evidence is forbidden")

    def write_json(self, relative, value):
        raw = _encode(value, MAX_JSON_BYTES)
        path = self._new_path(relative)
        temporary = path.parent / f"{_TEMP_PREFIX}{uuid.uuid4().hex}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError as exc:
                raise ArtifactError("Artifact already exists; overwriting evidence is forbidden") from exc
        finally:
            # This is only the exact temporary file created by this invocation.
            temporary.unlink()
            _sync_directory(path.parent)
        return _reference(relative, hashlib.sha256(raw).hexdigest(), len(raw))

    @contextmanager
    def _verified(self, ref, limit):
        if (not isinstance(ref, dict) or set(ref) != {"path", "sha256", "size_bytes"}
                or not isinstance(ref["sha256"], str)
                or re.fullmatch(r"[0-9a-f]{64}", ref["sha256"]) is None
                or type(ref["size_bytes"]) is not int or not 0 <= ref["size_bytes"] <= limit):
            raise ArtifactError("Invalid or oversized artifact reference")
        path = self._path(ref["path"])
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ArtifactError("Evidence must be a regular file without symlinks")
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            raise ArtifactError("Cannot open artifact evidence") from exc
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != ref["size_bytes"]:
                raise ArtifactError("Artifact size changed or file is not regular")
            digest, total = hashlib.sha256(), 0
            while True:
                chunk = source.read(min(_BLOCK_BYTES, limit + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit or total > ref["size_bytes"]:
                    raise ArtifactError("Artifact exceeds its declared size")
                digest.update(chunk)
            if total != ref["size_bytes"] or digest.hexdigest() != ref["sha256"]:
                raise ArtifactError("Artifact size or SHA256 changed")
            source.seek(0)
            yield source

    def read_json(self, ref):
        with self._verified(ref, MAX_JSON_BYTES) as source:
            raw = source.read(MAX_JSON_BYTES + 1)
            if len(raw) > MAX_JSON_BYTES:
                raise ArtifactError("JSON evidence exceeds its byte limit")
            return _decode(raw, MAX_JSON_BYTES)

    def trajectory(self, relative):
        return _Trajectory(self, relative)

    def iterate_jsonl(self, ref):
        """Verify the entire byte identity before yielding any bounded records."""
        with self._verified(ref, MAX_TRAJECTORY_BYTES) as source:
            total = 0
            while True:
                line = source.readline(MAX_RECORD_BYTES + 1)
                if not line:
                    return
                total += len(line)
                if (len(line) > MAX_RECORD_BYTES or total > MAX_TRAJECTORY_BYTES
                        or not line.endswith(b"\n")):
                    raise ArtifactError("Trajectory record exceeds limits or lacks its newline")
                value = _decode(line[:-1], MAX_RECORD_BYTES - 1)
                if not isinstance(value, dict):
                    raise ArtifactError("Trajectory records must be JSON objects")
                yield value


class _Trajectory:
    def __init__(self, store, relative):
        self._path = store._new_path(relative)
        try:
            descriptor = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError as exc:
            raise ArtifactError("Artifact already exists; overwriting evidence is forbidden") from exc
        self._output = os.fdopen(descriptor, "wb")
        self._relative = relative
        self._digest = hashlib.sha256()
        self._size = 0
        self._ref = None
        try:
            _sync_directory(self._path.parent)
        except BaseException:
            self.close()
            raise

    def append(self, value):
        if self._output.closed:
            raise ArtifactError("Trajectory is closed")
        if not isinstance(value, dict):
            raise ArtifactError("Trajectory records must be JSON objects")
        raw = _encode(value, MAX_RECORD_BYTES - 1) + b"\n"
        if self._size + len(raw) > MAX_TRAJECTORY_BYTES:
            raise ArtifactError("Trajectory exceeds its byte limit")
        try:
            self._output.write(raw)
            self._output.flush()
            os.fsync(self._output.fileno())
        except BaseException:
            self.close()
            raise
        self._digest.update(raw)
        self._size += len(raw)

    def finish(self):
        if self._ref is not None:
            return dict(self._ref)
        if self._output.closed:
            raise ArtifactError("Cannot finish an abandoned trajectory")
        try:
            self._output.flush()
            os.fsync(self._output.fileno())
        finally:
            self.close()
        _sync_directory(self._path.parent)
        self._ref = _reference(self._relative, self._digest.hexdigest(), self._size)
        return dict(self._ref)

    def close(self):
        self._output.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
