"""Restore the exact saved resource scene for native policy evaluation."""
from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path

from local_platform.composed_tasks.contract import integer
from local_platform.resources.models import Reference
from local_platform.scene_composition import worker as composition_worker
from local_platform.data_assets.dataset import file_digest, safe_path


def _ref(record):
    return Reference.model_validate(composition_worker._ref(record)).model_dump(mode="json")



@contextmanager
def _directory(path):
    original = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(original)



def _composition(entry, package):
    instance, task, scene = entry["instance"], entry["task"], entry["scene"]
    if (instance["kind"] != "instance" or task["kind"] != "task" or scene["kind"] != "scene"
            or instance["data"]["task"] != _ref(task) or task["data"]["scene"] != _ref(scene)):
        raise ValueError("Saved instance, task and scene version references differ")
    snapshot = entry["snapshot"]
    config = instance["data"]["static_configuration"]
    if config["native_snapshot"] != snapshot or config["scene"] != _ref(scene):
        raise ValueError("Saved instance snapshot or scene differs from its resource record")
    seed = integer(instance["data"]["seed"], "instance seed", 0, 2**63-1)
    nodes = deepcopy(entry["nodes"])
    for node in nodes:
        source = node["adaptation"] or node["asset"]
        path = node["entrypoint"]
        if path is not None:
            expected = "/".join((source["resource_id"], source["version_id"], source["data"]["entrypoint"]))
            if path != expected:
                raise ValueError("Staged entrypoint differs from its exact resource version")
            node["entrypoint"] = str(safe_path(package, path))
            for item in source["data"]["files"]:
                source_path = safe_path(package, "/".join((source["resource_id"], source["version_id"], item["path"])))
                if source_path.stat().st_size != item["size_bytes"] or file_digest(source_path) != item["sha256"]:
                    raise ValueError("Declared native resource source file differs")
    return {"scene": scene["data"], "nodes": nodes, "seed": seed, "steps": 1, "package_root": str(package)}
