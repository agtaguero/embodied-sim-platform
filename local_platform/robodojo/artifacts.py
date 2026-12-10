"""Pinned remote artifact verification, shared by setup and execution preflight."""
from concurrent.futures import ThreadPoolExecutor, wait
import fcntl
import hashlib
import json
import os
from pathlib import Path

from local_platform.native.artifacts import safe_target, verify_file
from .contracts import SPEC, read_json, sealed

# Share the I/O budget across simultaneous previews, freezes and queue requests.
_READERS = min(8, len(os.sched_getaffinity(0)))
_POOL = ThreadPoolExecutor(max_workers=_READERS, thread_name_prefix="robodojo-integrity")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def validate_inventory(files, component):
    sha = hashlib.sha256(canonical(files)).hexdigest()
    if (len(files) != component["file_count"]
            or sum(item["size_bytes"] for item in files) != component["total_bytes"]
            or sha != component["inventory_sha256"]):
        raise ValueError("Remote inventory differs from the reviewed pinned inventory")
    return sha


def _verified_files(root, files):
    # Keep small-file metadata reads together. Spread the large assets and Orbax
    # shards across readers, retaining the pinned report's order in the result.
    small, large = [], []
    for index, item in enumerate(files):
        (large if item["size_bytes"] >= 1024**2 else small).append((index, item))
    large.sort(key=lambda pair: pair[1]["size_bytes"], reverse=True)
    verified = [None] * len(files)

    def read(group):
        for index, item in group:
            verified[index] = verify_file(safe_target(root, item["path"]), item)

    if not large or _READERS == 1:
        read(small)
        read(large)
    else:
        groups = [large[i::_READERS] for i in range(min(_READERS, len(large)))]
        jobs = [_POOL.submit(read, group) for group in [small, *groups] if group]
        wait(jobs)  # Keep the shared installation lock until every reader exits.
        for job in jobs:
            job.result()
    return verified


def verify_installation(root, component):
    """Verify current files, never treating a past installation report as proof.

    The shared setup lock rejects in-progress downloads without waiting. The
    result records only installation integrity, not native/model qualification.
    Every call reads the current files and checks the pinned inventory and report.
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
        verified = _verified_files(root, files)
        if installation.get("files") != verified:
            raise ValueError("Installation report differs from verified current files")
    return sealed({**expected, "root": str(root), "files": verified,
                   "native_execution_validated": False, "model_inference_validated": False})
