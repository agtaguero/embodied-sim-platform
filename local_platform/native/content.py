"""Canonical JSON bytes, content digests and contained relative paths.

Dataset manifests, generation identities and resource-evaluation bindings all
hash with these exact rules; the module has no project dependencies.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def safe_path(directory, relative):
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError("Artifact path must be a relative POSIX path")
    name = PurePosixPath(relative)
    if name.is_absolute() or not name.parts or any(p in {"", ".", ".."} for p in relative.split("/")):
        raise ValueError("Unsafe artifact path")
    root = Path(directory).resolve()
    path = root.joinpath(*name.parts)
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != root and root in parent.parents):
        raise ValueError("Artifact symlinks are forbidden")
    if not path.resolve().is_relative_to(root):
        raise ValueError("Artifact escapes its dataset")
    return path
