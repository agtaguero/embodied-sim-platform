"""Read-only Pod mount paths declared by the image's registered native task."""
import json
from pathlib import Path, PurePosixPath
import re

from local_platform.robocasa_assets import MANIFEST, TREES
from ..artifacts import ordinary
from . import libero_inputs, maniskill_inputs, robocasa_inputs, robodojo_inputs, robotwin_inputs, simpler_inputs

ARCHIVE = "runtime-data.zip"
ROBOCASA_EVALUATION = "robocasa-native/pretrain-v4"
PREFIX = "robocasa-mimicgen/"
ROOT = Path(__file__).resolve().parents[3]


def task_id(name):
    if not isinstance(name, str) or not name.startswith(PREFIX):
        raise ValueError("Unknown registered native source layout")
    identifier = name[len(PREFIX):]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]+", identifier):
        raise ValueError("Invalid configured MimicGen task")
    return identifier


def mount_paths(definition, task):
    if definition.get("benchmark_id") == "robodojo":
        return {"assets": robodojo_inputs.MOUNT}
    if definition.get("benchmark_id") == "simpler":
        return dict(simpler_inputs.MOUNTS)
    if definition.get("benchmark_id") == "robotwin":
        return dict(robotwin_inputs.INVENTORIES[task["layout"]][0])
    if definition.get("benchmark_id") == "libero":
        return libero_inputs.mounts(definition)
    if definition.get("benchmark_id") == "maniskill":
        return maniskill_inputs.mounts(definition)
    if definition.get("id") == "robocasa-pretrain-default.v4" and definition.get("benchmark_id") == "robocasa":
        return {"inventory": str(PurePosixPath(MANIFEST).parent), **TREES}
    return robocasa_inputs.mount_paths(definition, task)


def registration(name):
    """Read the data declaration without importing a simulator or an executable provider."""
    if name == ROBOCASA_EVALUATION:
        protocol = json.loads(ordinary(ROOT, "config/evaluation-protocols/robocasa-pretrain-default.v4.json").read_bytes())
        assets = json.loads(ordinary(ROOT, "config/runtime-specs/robocasa/assets.json").read_bytes())
        source = json.loads(ordinary(ROOT, "config/runtime-specs/robocasa/source.json").read_bytes())
        if (protocol["id"] != "robocasa-pretrain-default.v4" or protocol["benchmark_id"] != "robocasa"
                or [row["revision"] for row in protocol["sources"] if row["id"] == "robocasa"] != [source["revision"]]
                or assets["manifest"] != MANIFEST or assets["schema"] != "robocasa-installed-assets-binding.v1"):
            raise ValueError("RoboCasa evaluation source differs from its registered protocol")
        return protocol, {"assets_manifest_sha256": assets["manifest_sha256"]}
    if isinstance(name, str) and name.startswith(robodojo_inputs.PREFIX):
        return robodojo_inputs.registration(ROOT, name)
    if name == simpler_inputs.LAYOUT:
        return simpler_inputs.registration(ROOT)
    if isinstance(name, str) and name in robotwin_inputs.INVENTORIES:
        return robotwin_inputs.registration(ROOT, name)
    if isinstance(name, str) and (name == libero_inputs.EVALUATION_LAYOUT or name.startswith(libero_inputs.PREFIX)):
        return libero_inputs.registration(ROOT, name)
    if isinstance(name, str) and name.startswith(maniskill_inputs.PREFIX):
        return maniskill_inputs.registration(ROOT, name)
    return robocasa_inputs.registration(ROOT, task_id(name))


def layout(name):
    return mount_paths(*registration(name))
