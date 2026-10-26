"""Fresh, task-scoped binding of adjust_bottle's functional-point semantics.

This supplements the existing RoboTwin source/assets checks; it is not a
general asset manifest or a lock against concurrent asset writers.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import PurePosixPath
import stat

FIELD = "robotwin_adjust_semantic_assets"
FILES = (
    "assets/objects/001_bottle/model_data13.json",
    "assets/objects/001_bottle/model_data16.json",
    "assets/embodiments/aloha-agilex/config.yml",
)
MAX_FILE_BYTES = 64 * 1024
# Reviewed whole-file config: fl/fr six-joint arms, joint7 + joint8 mimic,
# gripper scale [-.01, .045], dual_arm=True. No general YAML parser is needed
# in the control plane. Any config change requires a new reviewed provider.
CONFIG_SHA256 = "a4f043d2d4b44cca5ec47fb498a3194da3f87ff9530dcbfdcee1539a44423d57"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError("Semantic assets require unique string mapping keys")
        result[key] = value
    return result


def _finite(value):
    if type(value) in (int, float) and not _number(value):
        raise ValueError("Non-finite semantic asset value")
    if isinstance(value, dict):
        for child in value.values():
            _finite(child)
    elif isinstance(value, list):
        for child in value:
            _finite(child)


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validate_model(raw):
    value = json.loads(raw, object_pairs_hook=_unique)
    _finite(value)
    if not isinstance(value, dict):
        raise ValueError("Bottle semantic asset must be an object")
    scale, matrices = value.get("scale"), value.get("functional_matrix")
    if (not isinstance(scale, list) or len(scale) != 3
            or not all(_number(v) and v > 0 for v in scale)
            or not isinstance(matrices, list) or not matrices):
        raise ValueError("Invalid bottle scale or functional points")
    matrix = matrices[0]
    if (not isinstance(matrix, list) or len(matrix) != 4
            or any(not isinstance(row, list) or len(row) != 4
                   or not all(_number(v) for v in row) for row in matrix)
            or matrix[3] != [0, 0, 0, 1]
            or matrix[0][3] != 0 or matrix[2][3] != 0):
        raise ValueError("Unsupported bottle functional-point transform")


def _validate_config(raw):
    if hashlib.sha256(raw).hexdigest() != CONFIG_SHA256:
        raise ValueError("Unreviewed adjust_bottle embodiment configuration bytes")


def _stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _open_directory(parts, *, parent=None):
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY) if parent is None else os.dup(parent)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(root_fd, relative):
    parts = PurePosixPath(relative).parts
    parent = _open_directory(parts[:-1], parent=root_fd)
    try:
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_FILE_BYTES:
                raise ValueError("Semantic asset must be a bounded regular file: " + relative)
            def read_bytes():
                chunks, size = [], 0
                while True:
                    chunk = os.read(fd, MAX_FILE_BYTES + 1 - size)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise ValueError("Semantic asset exceeds parsing budget: " + relative)
                return b"".join(chunks)

            raw = read_bytes()
            # Filesystem timestamps can share a clock tick even after an
            # overwrite. Re-read these small files; stat equality alone does
            # not prove that the bytes stayed stable during this check.
            os.lseek(fd, 0, os.SEEK_SET)
            if (read_bytes() != raw or len(raw) != before.st_size or _stamp(os.fstat(fd)) != _stamp(before)
                    or _stamp(os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)) != _stamp(before)):
                raise ValueError("Semantic asset changed during fresh read: " + relative)
            return raw
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def asset_identity(source_path):
    """Read all three complete files on every call; no stat/hash cache."""
    source = str(source_path)
    path = PurePosixPath(source)
    if (not path.is_absolute() or str(path) != source or ".." in path.parts
            or source.startswith("//") or "\\" in source):
        raise ValueError("Semantic asset source must be a canonical absolute path")
    root = _open_directory(path.parts[1:])
    try:
        files = {}
        for name in FILES:
            raw = _read(root, name)
            try:
                if name.endswith(".json"):
                    _validate_model(raw.decode("utf-8"))
                else:
                    _validate_config(raw)
            except (UnicodeError, RecursionError) as exc:
                raise ValueError("Invalid semantic asset encoding/nesting: " + name) from exc
            files[name] = {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        reopened = _open_directory(path.parts[1:])
        try:
            if _stamp(os.fstat(root)) != _stamp(os.fstat(reopened)):
                raise ValueError("Semantic asset source changed during verification")
        finally:
            os.close(reopened)
    finally:
        os.close(root)
    identity = {"schema_version": "robotwin-adjust-semantic-assets.v1", "source_path": source,
                "task_id": "adjust_bottle", "robot_id": "aloha-agilex", "files": files}
    return {**identity, "sha256": _digest(identity)}


def verify_assets(execution):
    expected = execution.get(FIELD)
    if not isinstance(expected, dict) or expected.get("source_path") != execution.get("source_path"):
        raise ValueError("Missing or mismatched frozen adjust_bottle semantic binding")
    actual = asset_identity(execution["source_path"])
    if actual != expected:
        raise ValueError("adjust_bottle semantic assets differ from frozen execution")
    return actual
