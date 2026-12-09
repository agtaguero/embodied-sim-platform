"""Bind a trusted installed visual policy independently of the seven-task protocol."""
import json
import math
from pathlib import Path

from local_platform.native.model_mount import frozen_model_root
from ..evaluation_protocols import digest, get_protocol, inspect_sources
from ..native.input_identity import driver_identity, file_identity, tree_identity
from ..installation_paths import installation_path
from ..runtime_paths import runtime_python
from .contract import VISUAL_PROTOCOL
from .native import BOOTSTRAP, asset_root, runtime_root
from .preflight import implementation_sources, inspect_interpreter


def installed(project):
    mount = frozen_model_root()
    checkpoints = mount / "checkpoints" if mount else runtime_root(project) / ".models"
    registry = checkpoints / "maniskill-visual.json"
    if mount and registry.resolve() != registry:
        raise ValueError("The visual checkpoint registry must belong to its frozen revision")
    models = json.loads(registry.read_text()) if registry.is_file() else {}
    if not isinstance(models, dict):
        raise ValueError("Visual registry must be keyed by trusted model ID")
    if mount:
        for model in models.values():
            relative = Path(model["path"])
            path = checkpoints / relative
            if (relative.is_absolute() or ".." in relative.parts or path.resolve() != path
                    or not path.is_file()):
                raise ValueError("A frozen visual checkpoint must be a regular file in its revision")
            model["path"] = str(path)
    else:
        for model in models.values():
            model["path"] = installation_path(model["path"], checkpoints)
    return models


def freeze(project, streams, model_id, *, policy=None):
    model = installed(project).get(model_id)
    if not isinstance(model, dict):
        raise ValueError("Select an installed ManiSkill visual policy")
    path = Path(model.get("path", ""))
    if not path.is_absolute() or path.resolve(strict=True) != path or file_identity(path)["sha256"] != model.get("sha256"):
        raise ValueError("Visual policy artifact differs from its installed identity")
    protocol = get_protocol(VISUAL_PROTOCOL)
    task_ids = {row["task_id"] for row in protocol["configurations"]}
    supported = model.get("tasks")
    if (not isinstance(supported, list) or not supported or not all(isinstance(t, str) for t in supported)
            or set(supported) - task_ids or len(set(supported)) != len(supported)):
        raise ValueError("Invalid visual policy task coverage")
    adapter = model.get("action_adapter", "native")
    if (adapter not in ("native", "panda_ee_delta_pos")
            or (adapter != "native" and set(supported) - {"PushCube-v1", "PickCube-v1"})):
        raise ValueError("Invalid visual policy action mapping")
    root = runtime_root(project)
    spec = json.loads((project / "config/runtime-specs/maniskill/native-evaluation.json").read_text())
    runtime = inspect_interpreter(root, spec)
    site = runtime_python(root, "maniskill").parent.parent / "lib/python3.12/site-packages"
    sources = inspect_sources(VISUAL_PROTOCOL, {"maniskill": site}, include_task_files=True)
    if not sources["all_listed_files_match"]:
        raise ValueError("ManiSkill native sources differ from the protocol")
    tasks = {t["id"]: t for t in json.loads((project / "config/runtime-specs/maniskill/tasks.json").read_text())["tasks"]}
    assets = {}
    for stream in streams:
        if stream["task_id"] in supported:
            task = tasks[stream["task_id"]]
            for entry in task["task_assets"] + task["robot_assets"][stream["robot_id"]]:
                key = entry["path"]
                if key not in assets:
                    directory = asset_root(root)
                    path = directory / key
                    if (not path.resolve(strict=True).is_relative_to(directory)
                            or path.with_name(path.name + ".sim-platform-incomplete").exists()
                            or (path / ".sim-platform-incomplete").exists()):
                        raise ValueError(f"Incomplete native asset: {key}")
                    assets[key] = tree_identity(path)
    packages = list(spec["native_package_trees"])
    if adapter == "panda_ee_delta_pos":
        packages.append("pytorch_kinematics")
    value = {"schema": "maniskill-visual-preflight.v1", "model_id": model_id, "model": model,
             "runtime_root": str(root), "runtime": runtime, "driver": driver_identity(),
             "protocol_sha256": protocol["sha256"], "sources": sources, "external_assets": assets,
             "physx_library": tree_identity(asset_root(root) / "physx"),
             "native_packages": {name: tree_identity(site / name) for name in packages},
             "ffmpeg": file_identity(root / ".runtimes/tools/bin/ffmpeg"),
             "implementation": {name: file_identity(project / name) for name in implementation_sources(visual=True)}}
    if policy is not None:
        if (policy.get("checkpoint_id") != model_id or policy.get("checkpoint_sha256") != model["sha256"]
                or policy.get("device") != "cpu" or policy.get("torch") != spec["packages"]["torch"]
                or policy.get("policy_action_dimension") != 4):
            raise ValueError("Visual policy companion differs from the frozen checkpoint")
        value["policy"] = policy
    return {**value, "sha256": digest(value)}


def invocation(project, output, frozen, stream, *, paired_channel=None, wall_seconds=None):
    root = Path(frozen["runtime_root"])
    runtime = runtime_python(root, "maniskill")
    config = {k: v for k, v in stream.items() if k != "case_ids"}
    request = {"stream": config, "model": frozen["model"], "ffmpeg": str(root / ".runtimes/tools/bin/ffmpeg")}
    if paired_channel is not None:
        if not frozen.get("policy"):
            raise ValueError("Visual policy companion has no matching preflight")
        request["paired_policy"] = {"channel": paired_channel, "wall_seconds": wall_seconds}
    return {"visual": request, "cwd": str(output), "requested_cases": stream["requested_cases"],
            "catalog_sha256": frozen["protocol_sha256"], "runtime_root": str(root),
            "argv": ["bash", "-c", BOOTSTRAP, "maniskill-visual", str(project / "scripts/lib/runtime_paths.sh"),
                     str(root), str(output), str(runtime.parent.parent), str(project), str(runtime), "-Bu", "-m",
                     "local_platform.maniskill_execution.visual_worker", str(output / "request.json")]}


def prepare(spec):
    output = Path(spec["cwd"])
    output.mkdir(parents=True, exist_ok=False)
    (output / "home/.sapien").mkdir(parents=True)
    (output / "home/.sapien/physx").symlink_to(asset_root(Path(spec["runtime_root"])) / "physx")
    (output / "request.json").write_text(json.dumps(spec["visual"]))


def collect(spec, *, exit_code, cancelled=False):
    from .results import _artifact
    if exit_code and not cancelled:
        raise ValueError(f"Visual evaluator exited with {exit_code}")
    root = Path(spec["cwd"])
    stream = spec["visual"]["stream"]
    cases = []
    for i in range(stream["requested_cases"]):
        path = root / f"episode-{i}.json"
        if cancelled and not path.exists():
            break
        row = json.loads(path.read_text())
        if (row["episode_index"] != i or row["steps"] != stream["max_steps"]
                or not math.isfinite(row["return"]) or type(row["native_episode_seed"]) is not int
                or any(type(row[k]) != bool for k in ("success_once", "success_at_end"))):
            raise ValueError("Invalid native visual episode evidence")
        cases.append({**row, "video": _artifact(root / f"{i}.mp4")})
    metrics = {}
    if not cancelled:
        metrics = {key: sum(row[key] for row in cases) / len(cases)
                   for key in ("success_once", "success_at_end", "return")}
    return {"status": "cancelled" if cancelled else "completed", "cases": cases, "metrics": metrics,
            "requested_cases": stream["requested_cases"],
            "completed_cases": len(cases), "execution_errors": 0, "official_score_comparable": False,
            "video_decode_verified": False, "catalog_sha256": spec["catalog_sha256"]}
