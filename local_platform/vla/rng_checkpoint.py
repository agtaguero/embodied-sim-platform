"""Private, bounded JSON policy RNG checkpoints; no executable serialization."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from .benchmark_policy import PROFILE

SCHEMA = "libero-benchmark-policy-rng.v1"
MAX_BYTES = 256 * 1024
ALGORITHMS = {"pi05-libero", "oft-libero10", "groot17-libero10"}


def safe_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("RNG checkpoint identifier must be a bounded filename")
    return value


def _path(value):
    if not isinstance(value, (str, Path)):
        raise ValueError("RNG checkpoint path must be absolute")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("RNG checkpoint path must be absolute without parent traversal")
    return path


def checkpoint_path(directory, episode_id):
    return _path(directory) / (safe_identifier(episode_id) + ".json")


def _directory(path, *, create=False, private=False):
    """Traverse using dirfds/O_NOFOLLOW so no ancestor can redirect the access."""
    path = _path(path)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        info = os.fstat(fd)
        if private and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("RNG checkpoint directory must be owned and private (0700)")
        return fd
    except BaseException:
        os.close(fd)
        raise


def validate_directory(directory):
    fd = _directory(directory, create=True, private=True)
    os.close(fd)
    return str(_path(directory))


def validate_binding(binding):
    expected = {"profile_id", "task_id", "seed", "model_manifest_sha256", "weights_sha256", "algorithm"}
    if (not isinstance(binding, dict) or set(binding) != expected or binding["profile_id"] != PROFILE
            or not isinstance(binding["task_id"], str) or not 1 <= len(binding["task_id"]) <= 1024
            or type(binding["seed"]) is not int or not 0 <= binding["seed"] < 2**31
            or binding["algorithm"] not in ALGORITHMS
            or any(not isinstance(binding[key], str) or not re.fullmatch(r"[0-9a-f]{64}", binding[key])
                   for key in ("model_manifest_sha256", "weights_sha256"))):
        raise ValueError("RNG checkpoint binding is malformed or unsupported")
    return binding


def binding_for(config, adapter, benchmark_policy):
    binding = {key: benchmark_policy[key] for key in ("profile_id", "task_id", "seed")}
    binding.update(model_manifest_sha256=adapter.manifest_sha256, weights_sha256=adapter.weights_sha256,
                   algorithm=config.get("vla_key", adapter.manifest.get("algorithm")))
    return validate_binding(binding)


def _document(value, expected_binding=None):
    from .rng_state import validate_state
    if not isinstance(value, dict) or set(value) != {"schema", "episode_id", "binding", "state"} or value["schema"] != SCHEMA:
        raise ValueError("RNG checkpoint document schema differs")
    safe_identifier(value["episode_id"])
    validate_binding(value["binding"])
    if expected_binding is not None and value["binding"] != validate_binding(expected_binding):
        raise ValueError("RNG checkpoint model, task, seed or profile identity differs")
    validate_state(value["state"], value["binding"]["algorithm"])
    return value


def _read_bytes(path):
    path = _path(path)
    directory = _directory(path.parent)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                    or not 0 < info.st_size <= MAX_BYTES):
                raise ValueError("RNG checkpoint must be an owned, private, bounded regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                content = stream.read(MAX_BYTES + 1)
            if len(content) != info.st_size:
                raise ValueError("RNG checkpoint changed while reading")
            return content
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def validate_restore_descriptor(descriptor):
    if (not isinstance(descriptor, dict) or not {"path", "sha256"}.issubset(descriptor)
            or set(descriptor) - {"path", "sha256", "schema", "binding", "episode_id", "size_bytes"}
            or not isinstance(descriptor["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", descriptor["sha256"])):
        raise ValueError("RNG checkpoint restore descriptor is malformed")
    _path(descriptor["path"])
    return dict(descriptor)


def _loads(content):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate RNG checkpoint JSON field")
            result[key] = value
        return result
    return json.loads(content, object_pairs_hook=unique_object)


def read_checkpoint(descriptor, expected_binding=None):
    descriptor = validate_restore_descriptor(descriptor)
    content = _read_bytes(descriptor["path"])
    if hashlib.sha256(content).hexdigest() != descriptor["sha256"]:
        raise ValueError("RNG checkpoint SHA256 differs")
    value = _document(_loads(content), expected_binding)
    for key in ("schema", "binding", "episode_id"):
        if key in descriptor and descriptor[key] != value[key]:
            raise ValueError("RNG checkpoint descriptor identity differs from its contents")
    if "size_bytes" in descriptor and descriptor["size_bytes"] != len(content):
        raise ValueError("RNG checkpoint descriptor size differs")
    return value


def checkpoint_descriptor(path):
    content = _read_bytes(path)
    value = _document(_loads(content))
    return {"path": str(_path(path)), "sha256": hashlib.sha256(content).hexdigest(),
            "size_bytes": len(content), **{key: value[key] for key in ("schema", "binding", "episode_id")}}


def write_checkpoint(directory, episode_id, binding, state):
    value = _document({"schema": SCHEMA, "episode_id": episode_id, "binding": binding, "state": state})
    content = (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(content) > MAX_BYTES:
        raise ValueError("RNG checkpoint exceeds 256 KiB")
    path = checkpoint_path(directory, episode_id)
    fd = _directory(path.parent, create=True, private=True)
    temporary = ".rng-" + uuid.uuid4().hex + ".tmp"
    try:
        output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
        with os.fdopen(output, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic publication without replacing an earlier episode's evidence.
        os.link(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)
    return {"path": str(path), "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content),
            **{key: value[key] for key in ("schema", "binding", "episode_id")}}
