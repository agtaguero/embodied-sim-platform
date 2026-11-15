"""Content identities shared by native execution preflights; no GPU imports."""
import hashlib
import os
from pathlib import Path

from local_platform.evaluation_protocols import digest


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def file_identity(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Native identity requires a regular file: {path}")
    before = path.stat()
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError(f"Native input was replaced before reading: {path}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError(f"Native input changed while being read: {path}")
    if _stamp(before) != _stamp(path.stat()):
        raise ValueError(f"Native input changed while being frozen: {path}")
    return {"size_bytes": before.st_size, "sha256": checksum.hexdigest()}


def tree_identity(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"Missing independent native input tree: {root}")
    entries = {}
    for base, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(name for name in directories if name != "__pycache__")
        for name in directories:
            if (Path(base) / name).is_symlink():
                raise ValueError(f"Unbound native directory link: {Path(base) / name}")
        for name in sorted(files):
            path = Path(base) / name
            if name.endswith((".pyc", ".pyo")):
                continue
            entries[str(path.relative_to(root))] = file_identity(path)
            if len(entries) > 10_000:
                raise ValueError("Native input tree exceeds the explicit preflight file budget")
    if not entries:
        raise ValueError(f"Empty native input tree: {root}")
    return {"root": str(root), "files": len(entries), "size_bytes": sum(v["size_bytes"] for v in entries.values()),
            "sha256": digest(entries)}


def driver_identity():
    path = Path("/proc/driver/nvidia/version")
    with path.open("rb") as stream:
        value = stream.read(16 * 1024 + 1)
    if len(value) > 16 * 1024 or not value.startswith(b"NVRM version:"):
        raise ValueError("Unable to identify the loaded NVIDIA driver")
    return {"loaded_version": value.decode("utf-8").strip(), "sha256": hashlib.sha256(value).hexdigest()}
