"""Pinned remote artifact verification, shared by setup and execution preflight."""
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path

from .contracts import SPEC, read_json, sealed

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def validate_inventory(files, component):
    sha = hashlib.sha256(canonical(files)).hexdigest()
    if (len(files) != component["file_count"]
            or sum(item["size_bytes"] for item in files) != component["total_bytes"]
            or sha != component["inventory_sha256"]):
        raise ValueError("Remote inventory differs from the reviewed pinned inventory")
    return sha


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

def verify_installation(root, component):
    """Verify current files, never treating a past installation report as proof.

    The shared setup lock rejects in-progress downloads without waiting. The
    result records only installation integrity, not native/model qualification.
    Unchanged byte digests may be reused within the live process; every call
    checks paths, file identity, pinned inventory and installation report again.
    Call once per preflight and share its file inventory across task layouts.
    """
    root = Path(root)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("Installation root must be a canonical absolute directory")
    spec = read_json(SPEC / "asset-source.json")
    if component not in spec["components"]:
        raise ValueError("Unknown fixed artifact component")
    with safe_target(root, ".robodojo-download.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        files = read_json(safe_target(root, component + ".inventory.json"))
        inventory_sha = validate_inventory(files, spec["components"][component])
        installation = read_json(safe_target(root, component + ".installation.json"))
        expected = {"schema": "robodojo-asset-installation.v1", "component": component,
                    "repository": spec["repository"], "revision": spec["revision"],
                    "inventory_sha256": inventory_sha, "total_bytes": spec["components"][component]["total_bytes"]}
        if any(installation.get(key) != value for key, value in expected.items()):
            raise ValueError("Installation report differs from fixed artifact identity")
        verified = [verify_file(safe_target(root, item["path"]), item) for item in files]
        if installation.get("files") != verified:
            raise ValueError("Installation report differs from verified current files")
    return sealed({**expected, "root": str(root), "files": verified,
                   "native_execution_validated": False, "model_inference_validated": False})
