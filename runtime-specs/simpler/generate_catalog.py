"""Freeze actual prepackaged aliases and native scene variants from upstream AST."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

REVISION = "eddb5690749a1e34267807c0f7b5eede323918d7"
NATIVE_REVISION = "ef7a4d4fdf4b69f2c2154db5b15b9ac8dfe10682"
REPOSITORY = "https://github.com/simpler-env/SimplerEnv.git"


def generate(source):
    source = Path(source)
    for folder, expected in ((source, REVISION), (source / "ManiSkill2_real2sim", NATIVE_REVISION)):
        revision = subprocess.check_output(["git", "-C", str(folder), "rev-parse", "HEAD"], text=True).strip()
        if revision != expected:
            raise ValueError(f"Expected {expected}; got {revision}")
    relative = "simpler_env/__init__.py"
    raw = (source / relative).read_bytes()
    assignments = {n.targets[0].id: n.value for n in ast.parse(raw).body
                   if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    names = ast.literal_eval(assignments["ENVIRONMENTS"])
    mapping = ast.literal_eval(assignments["ENVIRONMENT_MAP"])
    if set(names) != set(mapping):
        raise ValueError("Upstream ENVIRONMENTS and ENVIRONMENT_MAP disagree")
    registered = {}
    for file in sorted((source / "ManiSkill2_real2sim/mani_skill2_real2sim/envs/custom_scenes").glob("*.py")):
        for node in ast.walk(ast.parse(file.read_bytes())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "register_env":
                name = ast.literal_eval(node.args[0])
                limit = next(ast.literal_eval(k.value) for k in node.keywords if k.arg == "max_episode_steps")
                registered[name] = {"max_episode_steps": limit, "source_file": str(file.relative_to(source))}
    tasks = []
    for name in names:
        native_id, kwargs = mapping[name]
        if native_id not in registered:
            raise ValueError(f"Alias {name} points at an unregistered scene")
        tasks.append({"id": name, "name": name.replace("_", " "), "native_id": native_id,
                      "suite": "visual_matching_widowx" if name.startswith("widowx") else "visual_matching_google_robot",
                      "env_kwargs": kwargs, "prepackaged_config": True, **registered[native_id]})
    # Native registrations are separate variants, not additional benchmark claims.
    for name, metadata in registered.items():
        tasks.append({"id": name, "name": name, "native_id": name, "suite": "native_scene_variants",
                      "env_kwargs": {}, "prepackaged_config": False, **metadata})
    return {"benchmark_id": "simpler", "source": {"repository": REPOSITORY, "revision": REVISION,
            "native_revision": NATIVE_REVISION, "registry_sha256": hashlib.sha256(raw).hexdigest()},
            "counting_note": "25 official prepackaged aliases plus native scene registrations; aliases share native tasks. Not a count of independent benchmark tasks.",
            "tasks": tasks}


if __name__ == "__main__":
    catalog = generate(sys.argv[1])
    destination = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("tasks.json")
    destination.write_text(json.dumps(catalog, indent=2) + "\n")
