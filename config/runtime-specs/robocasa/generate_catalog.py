"""Extract the complete official registry without importing a simulator."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys

REVISION = "2ce1aecdd76e29b52d32fdb160436c5a3e230b07"
REPOSITORY = "https://github.com/robocasa/robocasa.git"


def literal(node):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"dict", "OrderedDict"}:
        if node.args or any(k.arg is None for k in node.keywords):
            raise ValueError("Unexpected registry expression")
        return {k.arg: literal(k.value) for k in node.keywords}
    return ast.literal_eval(node)


def generate(source):
    source = Path(source)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        raise ValueError(f"Expected {REVISION}; got {revision}")
    relative = "robocasa/utils/dataset_registry.py"
    raw = (source / relative).read_bytes()
    registries = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"ATOMIC_TASK_DATASETS", "COMPOSITE_TASK_DATASETS"}:
                registries[name] = literal(node.value)
    imports = {}
    init_raw = (source / "robocasa/__init__.py").read_bytes()
    for node in ast.parse(init_raw).body:
        if isinstance(node, ast.ImportFrom) and node.module and ".composite." in node.module:
            for alias in node.names:
                imports[alias.name] = node.module.replace(".", "/") + ".py"
    tasks = []
    for suite, names in (("atomic", registries["ATOMIC_TASK_DATASETS"]), ("composite", imports)):
        registry = registries["ATOMIC_TASK_DATASETS" if suite == "atomic" else "COMPOSITE_TASK_DATASETS"]
        for name in names:
            details = registry.get(name, {})
            tasks.append({"id": name, "name": name, "native_id": name, "suite": suite,
                          "max_episode_steps": details.get("horizon", 1000),
                          "horizon_source": "official_dataset_registry" if details else "Kitchen.__init__ default; smoke only",
                          "protocol_available": bool(details),
                          "dataset_splits": [s for s in ("pretrain", "target") if s in details],
                          "source_file": imports.get(name, relative)})
    if len(tasks) != 365 or len({x["id"] for x in tasks}) != 365:
        raise ValueError("Official RoboCasa365 registry cardinality changed")
    return {"benchmark_id": "robocasa", "source": {"repository": REPOSITORY, "revision": REVISION,
            "registry_sha256": hashlib.sha256(raw).hexdigest(),
            "registration_sha256": hashlib.sha256(init_raw).hexdigest()}, "tasks": tasks}


if __name__ == "__main__":
    catalog = generate(sys.argv[1])
    destination = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("tasks.json")
    destination.write_text(json.dumps(catalog, indent=2) + "\n")
