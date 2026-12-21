"""Bind released ManiSkill trajectories to their image-registered replay presets."""

import json
import re

from ..artifacts import ordinary


PREFIX = "maniskill-public/"
REGISTRY = "config/generation/maniskill-public-replays.json"
PROVIDER = "maniskill_public_replay"
FILES = {"trajectory.h5", "trajectory.json"}


def mounts(source):
    identifier = source["id"]
    # Two PushT sources predate the maniskill-public- naming convention.
    if not isinstance(identifier, str) or not re.fullmatch(r"maniskill-[A-Za-z0-9_.-]+", identifier):
        raise ValueError("Invalid ManiSkill demonstration ID")
    return {"demonstrations": ".local-data/source-replay/" + identifier}


def records(source):
    files = source.get("files")
    if not isinstance(files, dict) or files.keys() != FILES:
        raise ValueError("Expected only the registered ManiSkill trajectory and metadata")
    rows = {}
    for name, row in files.items():
        if (not isinstance(row, dict) or type(row.get("size_bytes")) is not int or row["size_bytes"] <= 0
                or not isinstance(row.get("sha256"), str) or not re.fullmatch("[a-f0-9]{64}", row["sha256"])):
            raise ValueError("Invalid registered ManiSkill trajectory file")
        # These hashes describe the two extracted members. The upstream archive
        # can contain unrelated demonstrations for the same task.
        rows["demonstrations/" + name] = (row["size_bytes"], row["sha256"])
    return rows


def registration(root, name):
    catalog = json.loads(ordinary(root, REGISTRY).read_bytes())
    provider = json.loads(ordinary(root, "local_platform/generation/providers/maniskill_public_replay.json").read_bytes())
    if (catalog.get("schema_version") != "maniskill-public-replays.v1"
            or provider.get("schema_version") != "generation-provider.v1" or provider.get("id") != PROVIDER
            or provider.get("module") != PROVIDER or provider.get("resource_mode") != "gpu"
            or REGISTRY not in provider["sources"]):
        raise ValueError("The image does not register the ManiSkill public replay provider")
    selected = [row for row in catalog["sources"] if name == PREFIX + row["id"]]
    if len(selected) != 1 or selected[0].get("benchmark_id") != "maniskill":
        raise ValueError("Unregistered ManiSkill public replay source")
    source, = selected
    mounts(source)
    records(source)
    presets = {item["id"]: item for item in source["presets"]}
    if not presets or len(presets) != len(source["presets"]):
        raise ValueError("Invalid ManiSkill replay preset registrations")
    return source, presets


def check_recipe(source, presets, recipe, profile):
    preset = presets.get(recipe["id"])
    if (not preset or recipe.get("method") != "SOURCE_REPLAY" or recipe.get("backend_id") != "sapien"
            or recipe.get("official_source_id") != source["id"]
            or any(recipe.get(key) != source[key] for key in ("benchmark_id", "task_id", "robot_id"))
            or recipe.get("replay_preset") != preset or recipe.get("control_mode") != preset["control_mode"]):
        raise ValueError("ManiSkill 配方与发布的来源、控制方式或回放预设不匹配")
    files = records(source)
    binding = profile.source_artifact
    if (binding["file_count"] != len(files)
            or binding["expanded_bytes"] != sum(size for size, _ in files.values())):
        raise ValueError("ManiSkill 轨迹包的文件数或展开大小与登记不符")
    if not profile.resources.gpu_count:
        raise ValueError("ManiSkill 公开回放需要分配 GPU")
