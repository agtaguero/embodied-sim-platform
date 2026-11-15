from local_platform.native.artifacts import safe_target, verify_file, _file_digests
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
