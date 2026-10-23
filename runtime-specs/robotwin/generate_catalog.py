"""Extract official all_tasks.yml and task-specific limits using stdlib only."""
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

REVISION = "ea8b21121ebb3cd201ff5b3fe361944ac94eda3f"
REPOSITORY = "https://github.com/RoboTwin-Platform/RoboTwin.git"


def generate(source):
    source = Path(source)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        raise ValueError(f"Expected {REVISION}; got {revision}")
    relative = "env_cfg/eval/all_tasks.yml"
    raw = (source / relative).read_bytes()
    names = re.findall(r"^  - ([a-z0-9_]+)$", raw.decode(), re.M)
    limits_path = "env_cfg/task_config/_eval_step_limit.yml"
    limits = dict((name, int(value)) for name, value in re.findall(r"^([a-z0-9_]+): (\d+)$", (source / limits_path).read_text(), re.M))
    if len(names) != 50 or len(set(names)) != 50 or set(names) != set(limits):
        raise ValueError("Official 50 task registry and step limits do not agree")
    tasks = []
    for name in names:
        if not (source / "envs" / f"{name}.py").is_file():
            raise ValueError(f"Missing native task implementation: {name}")
        code = ast.parse((source / "envs" / f"{name}.py").read_bytes())
        calls = {n.func.id for n in ast.walk(code) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        external_objects = any(any(token in call for token in ("actor", "glb", "urdf", "bottle", "bowl")) for call in calls)
        tasks.append({"id": name, "name": name.replace("_", " "), "native_id": name, "suite": "bimanual",
                      "max_episode_steps": limits[name], "task_configs": ["clean", "randomized"],
                      "requires_object_assets": external_objects,
                      "source_file": f"envs/{name}.py"})
    return {"benchmark_id": "robotwin", "source": {"repository": REPOSITORY, "revision": REVISION,
            "registry_sha256": hashlib.sha256(raw).hexdigest(),
            "step_limits_sha256": hashlib.sha256((source / limits_path).read_bytes()).hexdigest()}, "tasks": tasks}


if __name__ == "__main__":
    catalog = generate(sys.argv[1])
    destination = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("tasks.json")
    destination.write_text(json.dumps(catalog, indent=2) + "\n")
