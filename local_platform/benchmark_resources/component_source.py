"""Attribute installed RoboDojo and Simpler files to their pinned asset component."""
from functools import lru_cache
import hashlib
import json
import re
import subprocess

from local_platform.native.environment import allowed_environment
from local_platform.robodojo.artifacts import validate_inventory
from local_platform.resources.service import digest


def _git_blob(data):
    sha = hashlib.sha1(f"blob {len(data)}\0".encode())
    sha.update(data)
    return sha.hexdigest()


@lru_cache(maxsize=4)
def _installed_inventory(path, stamp, count, size, expected):
    if stamp[2] > 16 * 1024**2:
        raise ValueError("Asset inventory exceeds the metadata budget")
    rows = json.loads(path.read_bytes())
    validate_inventory(rows, {"file_count": count, "total_bytes": size, "inventory_sha256": expected})
    return {row["path"]: row for row in rows}


def _robodojo(project, root, revision, files, blobs):
    base = root.parent.parent
    if root.parent.name != "Assets" or base.name != revision:
        return False
    try:
        spec = json.loads((project / "config/runtime-specs/robodojo/asset-source.json").read_bytes())
        if spec["revision"] != revision:
            return False
        path = base / "assets.inventory.json"
        stat = path.stat()
        if path.is_symlink() or not path.is_file():
            return False
        component = spec["components"]["assets"]
        rows = _installed_inventory(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns),
                                    component["file_count"], component["total_bytes"], component["inventory_sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        # Missing or inconsistent optional component metadata cannot attest a revision.
        # The caller has already collected the selected asset bytes for the snapshot.
        return False
    for file in files:
        name = file["path"]
        row = rows.get((root.relative_to(base) / name).as_posix())
        if row is None or row["size_bytes"] != file["size_bytes"]:
            return False
        if row.get("lfs_sha256"):
            if row["lfs_sha256"] != file["sha256"]:
                return False
        elif row.get("git_blob_sha1") != _git_blob(blobs[name]):
            return False
    return True


def _simpler(root, key, revision, files, blobs):
    native = root.parents[1] if key == "robots" else root.parent
    if native.name != "ManiSkill2_real2sim":
        return False
    git = ["git", "--literal-pathspecs", "-C", str(native)]
    env = allowed_environment(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    head = subprocess.run([*git, "rev-parse", "--show-toplevel", "HEAD"], capture_output=True, timeout=5, env=env)
    if head.returncode or head.stdout.decode().splitlines() != [str(native), revision]:
        return False
    by_path = {(root.relative_to(native) / f["path"]).as_posix(): f["path"] for f in files}
    tree = subprocess.run([*git, "ls-tree", "-z", revision, "--", *by_path], capture_output=True, timeout=5, env=env)
    if tree.returncode:
        return False
    found = {}
    for line in tree.stdout.rstrip(b"\0").split(b"\0"):
        if not line:
            continue
        info, name = line.split(b"\t", 1)
        mode, kind, oid = info.decode().split()
        if kind == "blob" and mode in ("100644", "100755"):
            found[name.decode()] = oid
    return found.keys() == by_path.keys() and all(found[p] == _git_blob(blobs[name]) for p, name in by_path.items())


def asset_version(project, benchmark, root, source, files, blobs):
    if benchmark not in ("robodojo", "simpler"):
        return None
    field = "asset_revision" if benchmark == "robodojo" else "native_revision"
    revision = source.get(field)
    if isinstance(revision, str) and re.fullmatch("[0-9a-f]{40}", revision):
        try:
            if benchmark == "robodojo" and _robodojo(project, root.path, revision, files, blobs):
                return revision
            if benchmark == "simpler" and _simpler(root.path, root.key, revision, files, blobs):
                return revision
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            # Portable installations may contain only the snapshotted assets.
            pass
    return "installed-snapshot:" + digest(files)
