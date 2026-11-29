"""Verified RoboDojo object packages and their mount-relative robot configs."""
from hashlib import sha256
import json
from pathlib import Path

from local_platform.robodojo.artifacts import validate_inventory
from local_platform.robodojo.asset_config import render_configuration
from local_platform.robodojo.contracts import ASSET_REVISION, DEFAULT_PROTOCOL, digest
from ..artifacts import ordinary, relative


PREFIX = "robodojo-native/"
MOUNT = ".runtimes/assets/robodojo/" + ASSET_REVISION
# Content hashes of the complete locally hydrated official inventories, including
# the SHA256 of ordinary upstream Git blobs whose publisher identity is SHA1.
FILE_HASHES = {
    "assets": "4a418282babf6d72f5c627cbada63b288ee9c9a7d0f8332d7af2ecf91cbefdd0",
    "assets-stack-bowls-seed0": "b35cbaa77f3e9fa6d10c1ddeca18a2d1003b7be91ba2c4e1aa10adbab9d4d464",
}


def registration(root, layout):
    component = layout.removeprefix(PREFIX)
    if component not in FILE_HASHES:
        raise ValueError("Unknown RoboDojo scene package")
    protocol = json.loads(ordinary(root, f"config/evaluation-protocols/{DEFAULT_PROTOCOL}.json").read_bytes())
    spec = json.loads(ordinary(root, "config/runtime-specs/robodojo/asset-source.json").read_bytes())
    if protocol["benchmark_id"] != "robodojo" or spec["revision"] != ASSET_REVISION:
        raise ValueError("RoboDojo package differs from its registered protocol")
    return protocol, {"component": component, "spec": spec["components"][component]}


def records(task, read):
    component = task["component"]
    result = {"assets/.robodojo-download.lock": (0, sha256(b"").hexdigest())}

    def metadata(suffix):
        name = f"assets/{component}.{suffix}.json"
        raw = read(name, 16 * 1024**2)
        result[name] = (len(raw), sha256(raw).hexdigest())
        return json.loads(raw)

    validate_inventory(metadata("inventory"), task["spec"])
    verified = metadata("installation")["files"]
    if digest(verified) != FILE_HASHES[component]:
        raise ValueError("RoboDojo asset files differ from their fixed hydrated inventory")
    for row in verified:
        result["assets/" + relative(row["path"])] = row["size_bytes"], row["sha256"]
    return result


def derived(files, read, runtime_root):
    """The upstream planner YAML contains the asset root as seen by the worker."""
    result = {}
    for name, (_, checksum) in files.items():
        if name.startswith("assets/Assets/Robots/") and name.endswith("_tmp.yml"):
            template = read(name, 1024 * 1024)
            if sha256(template).hexdigest() != checksum:
                raise ValueError("RoboDojo planner template differs from the pinned source")
            output = name.removesuffix("_tmp.yml") + ".yml"
            if output in files:
                raise ValueError("Derived RoboDojo config collides with a registered asset")
            result[output] = render_configuration(template, Path(runtime_root) / MOUNT)
    return result
