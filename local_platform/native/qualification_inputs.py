"""Qualification input inventory and bounded filesystem snapshots."""
from pathlib import Path
from .policy_protocol import file_sha256
MAX_FILES = 20000

def http_error(status, message):
    from fastapi import HTTPException  # The native capture environment needs no control-plane packages.
    return HTTPException(status, message)


def sha256(path):
    return file_sha256(path)


def file_stamp(path):
    path = Path(path)
    value = path.stat()
    if not path.is_file():
        raise ValueError(f"Qualification input is not a regular file: {path}")
    return {"resolved": str(path.resolve()), "device": value.st_dev, "inode": value.st_ino,
            "size": value.st_size, "mtime_ns": value.st_mtime_ns, "ctime_ns": value.st_ctime_ns}


def snapshot(paths):
    unique = sorted(set(map(str, paths)))
    if len(unique) > MAX_FILES:
        raise ValueError("Qualification input inventory exceeds its file budget")
    return {path: file_stamp(path) for path in unique}
