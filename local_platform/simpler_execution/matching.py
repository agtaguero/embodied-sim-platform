"""Resolve the pinned Visual Matching environment independently of the policy."""
import json
import os
import re
from pathlib import Path

from local_platform.evaluation_protocols import digest
from local_platform.runtime_paths import runtime_python

PROTOCOL = "simpler-visual-matching.v1"
PRESETS = "config/runtime-specs/simpler/protocol-presets.json"
ROBOTS = ("Google Robot", "WidowX")


def installation(project):
    return Path(os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", project)).resolve(strict=True)


def presets(project, configurations):
    rows = {row["id"]: row for row in json.loads((project / PRESETS).read_text())["presets"]}
    selected = {}
    for config in configurations:
        preset = rows[config["id"]]
        if digest(preset) != config["preset_sha256"]:
            raise ValueError("Simpler native preset differs from its protocol")
        selected[config["id"]] = preset
    return selected


def policies(project):
    """Deployment-owned model packages, addressed by ID only in execution requests."""
    root = installation(project)
    registry = root / ".models/simpler-policies.json"
    extra = json.loads(registry.read_text()) if registry.exists() else {}
    if not isinstance(extra, dict):
        raise ValueError("Expected Simpler policy declarations keyed by model ID")
    octo_ids = ("octo-base", "octo-small")
    models = {key: {"kind": "octo", "runtime": "policy-octo", "robots": list(ROBOTS)}
              for key in octo_ids if (root / ".models/octo" / key).is_dir()}
    for key, value in extra.items():
        if (key in octo_ids or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", key)
                or not isinstance(value, dict) or not isinstance(value.get("robots"), list)
                or not value["robots"] or any(robot not in ROBOTS for robot in value["robots"])):
            raise ValueError("Invalid installed Simpler model declaration")
        runtime_python(root, value.get("runtime"))
        models[key] = {**value, "kind": "native_policy"}
    return models


def invocation(preset, model_id, output):
    env, grid = preset["env_kwargs"], preset["reset_grid"]
    args = ["simpler_env/main_inference.py", "--policy-model", model_id, "--ckpt-path", model_id,
            "--robot", env["robot"], "--policy-setup", "google_robot" if env["robot"] == "google_robot_static" else "widowx_bridge",
            "--env-name", preset["task_id"], "--scene-name", env["scene_name"],
            "--control-freq", str(env["control_freq"]), "--sim-freq", str(env["sim_freq"]),
            "--max-episode-steps", str(preset["max_episode_steps"]), "--rgb-overlay-path", env["rgb_overlay_path"],
            "--logging-dir", str(output)]
    # The worker reads canonical JSON. The issuer must reproduce the same argv
    # even when its in-memory preset came directly from the source catalog.
    for key, values in sorted(grid.items()):
        args.append("--" + key.replace("_", "-"))
        if isinstance(values, list):
            args.extend(str(v) for v in values)
        else:
            args.append(str(values))
    if env.get("shader_dir") == "rt":
        args.append("--enable-raytracing")
    excluded = {"robot", "scene_name", "control_freq", "sim_freq", "shader_dir", "camera_cfgs", "rgb_overlay_path", "rgb_overlay_cameras"}
    extra = [f"{key}={value}" for key, value in sorted(env.items()) if key not in excluded]
    if extra:
        args.extend(["--additional-env-build-kwargs", *extra])
    return args
