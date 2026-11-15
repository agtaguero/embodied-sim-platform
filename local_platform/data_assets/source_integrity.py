"""Pinned source bytes shared by acquisition and generation."""
import functools
import hashlib
from pathlib import Path

def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@functools.lru_cache(maxsize=32)
def cached_hash(path, stamp):
    return file_hash(path)


def checked_file(path, expected, *, fresh=False):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Official source missing or not a regular file: " + str(path))
    before = path.stat()
    if before.st_size != expected["size_bytes"]:
        raise ValueError("Official source size differs: " + str(path))
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    actual = file_hash(path) if fresh else cached_hash(str(path), stamp)
    after = path.stat()
    after_stamp = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    if actual != expected["sha256"]:
        raise ValueError(f"Official source checksum differs: {path}; expected={expected['sha256']}; actual={actual}")
    if after_stamp != stamp:
        raise ValueError("Official source file changed during verification: " + str(path))
    return {"path": str(path.absolute()), "sha256": actual, "size_bytes": before.st_size}
