"""Frozen MDL inputs of the RoboDojo camera stand, external to both role images."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from ..runtime_paths import runtime_env
from .contracts import ASSET_REVISION, integer, regular_bytes, sha256_string

LOCK = "config/runtime-specs/robodojo/image-inputs/camera-materials.lock.json"
STAND = "Assets/Object/RoboDojo/Geometry/camera_stand/00000/object.usd"
BASE = "https://omniverse-content-production.s3.us-west-2.amazonaws.com/Materials/2023_1/Base/"
SHARE = "share/robodojo/camera-materials"


def directory(project):
    return runtime_env(project, "robodojo") / SHARE


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate camera material key")
    return result


def _raw(code_root):
    return regular_bytes(Path(code_root) / LOCK, limit=32 * 1024)


def subpath(code_root):
    return "robodojo-kit/" + sha256(_raw(code_root)).hexdigest() + "/camera"


def load(code_root):
    raw = _raw(code_root)
    lock = json.loads(raw, object_pairs_hook=_unique)
    files = lock["files"]
    if (lock["schema"] != "sim-platform-robodojo-camera-materials.v1" or lock["asset_revision"] != ASSET_REVISION
            or lock["base_url"] != BASE or not isinstance(files, dict) or len(files) != 9
            or {name for name in files if name.endswith(".mdl")} != {
                "Metals/Aluminum_Anodized.mdl", "Metals/Aluminum_Cast.mdl", "Plastics/Plastic_ABS.mdl"}):
        raise ValueError("Unexpected RoboDojo camera material lock")
    sha256_string(lock["object_sha256"])
    for name, row in files.items():
        if not re.fullmatch(r"(?:Metals|Plastics)/[A-Za-z0-9_]+(?:\.mdl|/[A-Za-z0-9_]+\.png)", name):
            raise ValueError("Invalid camera material path")
        integer(row["bytes"], "material bytes", 1, 16 * 1024**2)
        sha256_string(row["sha256"])
    return lock, sha256(raw).hexdigest()


def check_tree(root, files, *, readonly):
    """Only declared direct children. Refuse extra resolver inputs, links and submounts with write access."""
    if root.resolve(strict=True) != root:
        raise ValueError("Unexpected camera material root")
    expected = set(map(Path, files))
    parents = {parent for path in expected for parent in path.parents}
    for parent in sorted(parents):
        folder = root / parent
        children = {p.name for p in expected | parents if p != parent and p.parent == parent}
        if (not stat.S_ISDIR(folder.lstat().st_mode) or folder.resolve() != folder
                or (readonly and not os.statvfs(folder).f_flag & os.ST_RDONLY)
                or {p.name for p in folder.iterdir()} != children):
            raise ValueError("Unexpected camera material directory")
    for name, pin in files.items():
        path = root / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size != pin["bytes"]
                or (readonly and not os.statvfs(path).f_flag & os.ST_RDONLY)
                or sha256(regular_bytes(path, limit=pin["bytes"])).hexdigest() != pin["sha256"]):
            raise ValueError("Camera material differs from read-only lock: " + name)


def verify(project, code_root):
    lock, digest = load(code_root)
    try:
        check_tree(directory(project), lock["files"], readonly=True)
    except OSError as exc:
        raise ValueError("Missing or unreadable RoboDojo camera materials") from exc
    return dict(lock_sha256=digest, object_sha256=lock["object_sha256"], files=len(lock["files"]))
