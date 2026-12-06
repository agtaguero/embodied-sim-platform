"""Freeze native input bytes outside queue locks, without initializing a GPU."""
from local_platform.native.source_identity import execution_sources
import json
from pathlib import Path
import subprocess

from ..evaluation_protocols import digest, get_protocol, inspect_sources
from local_platform.native.input_identity import file_identity, tree_identity, driver_identity
from local_platform.native.runtime_identity import runtime_identity
from ..runtime_paths import runtime_python, runtime_source
from .contract import PROTOCOL_IDS
from .native import CATALOG, asset_root, runtime_root, verified_bytes
from local_platform.native.environment import allowed_environment


def implementation_sources(*, visual=False):
    """Repository code and fixed inputs bound into the ManiSkill preflight."""
    names = ["local_platform/maniskill_execution/" + name for name in
             ("__init__.py", "native.py", "results.py", "contract.py", "preflight.py", "process.py", "models.py", "service.py")]
    names += ["local_platform/native/runtime_identity.py", "local_platform/runtime_paths.py",
              "local_platform/native/processes.py", "local_platform/native/input_identity.py", "local_platform/native/execution_service.py", "scripts/lib/runtime_paths.sh",
              "config/runtime-specs/maniskill/tasks.json",
              "config/runtime-specs/maniskill/native-evaluation.json"]
    names.append("local_platform/maniskill_execution/visual_worker.py" if visual else CATALOG)
    if visual:
        names.extend(["local_platform/maniskill_execution/paired.py", "local_platform/maniskill_execution/paired_visual_policy.py",
                      "local_platform/maniskill_execution/visual.py"])
    return execution_sources(names)


def inspect_interpreter(project, specification):
    python = runtime_python(project, "maniskill")
    environment = python.parent.parent
    value = runtime_identity(python)
    if (value["python"] != str(python) or value["python_version"] != specification["python_version"]
            or any(value["versions"].get(k) != v for k, v in specification["packages"].items())):
        raise ValueError("ManiSkill interpreter or fixed native evaluation dependencies differ")
    probe = subprocess.run([str(python), "-I", "-c",
        "import json,sys;print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,'path':sys.path}))"],
        text=True, capture_output=True, check=True, timeout=15, env=allowed_environment())
    paths = json.loads(probe.stdout)
    base = Path(paths["base_prefix"]).resolve(strict=True)
    if paths["prefix"] != str(environment) or not base.is_relative_to(project / ".runtimes/python"):
        raise ValueError("ManiSkill must use its independent environment and project Python base")
    for name in paths["path"]:
        path = Path(name).resolve()
        if not (path.is_relative_to(environment) or path.is_relative_to(base)):
            raise ValueError(f"ManiSkill imports outside its independent environment: {path}")
    metadata = value.pop("metadata_files")
    if any(not Path(path).resolve(strict=True).is_relative_to(environment) for path in metadata):
        raise ValueError("ManiSkill distribution metadata refers to another environment")
    value.update(import_paths=paths, metadata_sha256=digest({path: file_identity(path) for path in metadata}),
                 venv_config=file_identity(environment / "pyvenv.cfg"))
    return value


def freeze(project, *, protocol_id, configurations, policy=None):
    project = Path(project).resolve(strict=True)
    installation = runtime_root(project)
    if protocol_id not in PROTOCOL_IDS:
        raise ValueError("Unsupported native ManiSkill protocol")
    if (not isinstance(configurations, list) or not configurations or len(configurations) > 26
            or any(not isinstance(c, str) for c in configurations) or len(set(configurations)) != len(configurations)):
        raise ValueError("Select one to 26 distinct fixed checkpoint bindings")
    protocol = get_protocol(protocol_id)
    allowed = {row["id"] for row in protocol["configurations"]}
    if set(configurations) - allowed:
        raise ValueError("Checkpoint selection is outside the fixed protocol")
    catalog = json.loads((project / CATALOG).read_text())
    specification_path = project / "config/runtime-specs/maniskill/native-evaluation.json"
    specification = json.loads(specification_path.read_text())
    runtime = inspect_interpreter(installation, specification)
    site = runtime_python(installation, "maniskill").parent.parent / "lib/python3.12/site-packages"
    sources = inspect_sources(protocol_id, {"platform": project, "maniskill": site,
        "maniskill_ppo": runtime_source(installation, "maniskill-ppo-source") / "v3.0.1"}, include_task_files=True)
    if not sources["all_listed_files_match"]:
        mismatches = [row["path"] for row in sources["files"] if row["status"] != "matched"]
        raise ValueError("Fixed native protocol source differs: " + ", ".join(mismatches[:5]))
    native_packages = {name: tree_identity(site / name) for name in specification["native_package_trees"]}
    verified_bytes(installation, catalog["physx_library"])
    asset_directory = asset_root(installation)
    tasks = {row["id"]: row for row in json.loads((project / "config/runtime-specs/maniskill/tasks.json").read_text())["tasks"]}
    bindings = {row["id"]: row for row in catalog["checkpoints"]}
    assets, selected = {}, {}
    for identifier in configurations:
        binding = bindings[identifier]
        verified_bytes(installation, binding["checkpoint"])
        verified_bytes(installation, binding["metadata"])
        task = tasks[binding["task_id"]]
        required = list(task["task_assets"])
        for robot in binding["robot_ids"]:
            required.extend(task["robot_assets"][robot])
        for item in required:
            path = asset_directory / item["path"]
            if not path.resolve(strict=True).is_relative_to(asset_directory):
                raise ValueError("Robot asset leaves the canonical asset installation")
            if path.with_name(path.name + ".sim-platform-incomplete").exists() or (path / ".sim-platform-incomplete").exists():
                raise ValueError(f"Native asset installation is incomplete: {path}")
            if item["path"] not in assets:
                assets[item["path"]] = tree_identity(path)
        selected[identifier] = binding
    implementation_names = implementation_sources()
    if policy is not None:
        binding = selected.get(policy["checkpoint_id"])
        if (len(selected) != 1 or binding is None or policy["checkpoint_sha256"] != binding["checkpoint"]["sha256"]
                or policy["source_sha256"] != catalog["native_evaluator"]["sha256"] or policy["device"] != "cpu"
                or policy["torch"] != specification["packages"]["torch"]
                or any(policy[key] != binding[key] for key in ("action_dimension", "observation_dimension"))):
            raise ValueError("Policy container differs from the fixed native ManiSkill binding")
        implementation_names = execution_sources([*implementation_names,
            *["local_platform/maniskill_execution/" + entry for entry in ("paired.py", "paired_evaluator.py", "paired_policy.py")]])
    value = {**({"paired_policy": policy} if policy is not None else {}), "schema_version": "maniskill-native-preflight.v1", "protocol_id": protocol_id,
             "code_root": str(project), "runtime_root": str(installation),
             "protocol_sha256": protocol["sha256"], "runtime": runtime, "sources": sources,
             "driver": driver_identity(),
             "native_packages": native_packages, "external_assets": assets, "bindings": selected,
             "physx_library": catalog["physx_library"], "identity_scope": specification["identity_scope"],
             "implementation": {name: file_identity(project / name) for name in implementation_names},
             "native_execution_validated": False, "official_score_available": False}
    return {**value, "sha256": digest(value)}
