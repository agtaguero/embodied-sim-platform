"""Pinned file verification shared by installers and native preflights."""
from functools import lru_cache
import hashlib
import os

def safe_target(root, relative):
    target = root / relative
    for part in (target, *target.parents):
        if part == root.parent:
            break
        if part.is_symlink():
            raise ValueError(f"Refusing symlink in download target: {part}")
    if not target.resolve().is_relative_to(root):
        raise ValueError("Download target escapes destination")
    return target


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=32768)
def _file_digests(path, fingerprint, git_blob):
    """Reuse verified bytes in this process only while file identity is unchanged.

    ctime detects same-size writes even if mtime is restored. No installation
    report supplies cache entries; a cold process always reads the full bytes.
    The bound covers the pinned asset and checkpoint inventory without growing
    indefinitely when installations are replaced.
    """
    sha = hashlib.sha256()
    git_sha = hashlib.sha1(f"blob {fingerprint[3]}\0".encode()) if git_blob else None
    with path.open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != fingerprint:
            raise ValueError(f"Artifact changed while verifying: {path}")
        for block in iter(lambda: stream.read(8 * 1024**2), b""):
            sha.update(block)
            if git_sha is not None:
                git_sha.update(block)
        if _fingerprint(os.fstat(stream.fileno())) != fingerprint:
            raise ValueError(f"Artifact changed while verifying: {path}")
    if path.is_symlink() or _fingerprint(path.stat()) != fingerprint:
        raise ValueError(f"Artifact changed while verifying: {path}")
    return sha.hexdigest(), git_sha.hexdigest() if git_sha is not None else None


def verify_file(path, item):
    if not path.is_file() or path.is_symlink() or path.stat().st_size != item["size_bytes"]:
        raise ValueError(f"Missing file or size mismatch: {item['path']}")
    before = _fingerprint(path.stat())
    actual, git_digest = _file_digests(path, before, "lfs_sha256" not in item)
    # Check again on cache hits too; cached digests never bypass path validation
    # or comparison with the caller's currently pinned inventory.
    if path.is_symlink() or before != _fingerprint(path.stat()):
        raise ValueError(f"Artifact changed while verifying: {item['path']}")
    if (actual != item["lfs_sha256"] if "lfs_sha256" in item else git_digest != item["git_blob_sha1"]):
        raise ValueError(f"Remote object digest mismatch: {item['path']}")
    return {**item, "sha256": actual}
