"""Native SimplerEnv visual matching presets and registered scene variants."""
from __future__ import annotations

import math
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

from .robocasa import catalog, require_nvidia_gpu, selected_task, verified_source, versions
from local_platform.native.environment import allowed_environment


def protocol_preset(preset_id, task):
    if not preset_id:
        return None
    path = Path(__file__).resolve().parents[2] / "config/runtime-specs/simpler/protocol-presets.json"
    presets = json.loads(path.read_text())["presets"]
    preset = next((p for p in presets if p["id"] == preset_id), None)
    if preset is None:
        raise ValueError(f"Unknown official Simpler protocol preset: {preset_id}")
    if preset["native_id"] != task["native_id"]:
        raise ValueError("Simpler protocol preset is bound to a different native task")
    return preset


def protocol_reset(grid, index):
    """Follow the upstream evaluator's Cartesian-product iteration ordering."""
    import numpy as np
    from sapien.core import Pose
    from transforms3d.euler import euler2quat
    def points(values):
        return np.linspace(values[0], values[1], int(values[2])).tolist()
    rotations = grid["robot_init_rot_rpy_range"]
    quats = [(Pose(q=euler2quat(r, p, y)) * Pose(q=grid["robot_init_rot_quat_center"])).q.tolist()
             for r in points(rotations[:3]) for p in points(rotations[3:6]) for y in points(rotations[6:])]
    axes = [points(grid["robot_init_x_range"]), points(grid["robot_init_y_range"]), quats]
    if grid["obj_variation_mode"] == "xy":
        axes += [points(grid["obj_init_x_range"]), points(grid["obj_init_y_range"])]
    else:
        axes += [list(range(*grid["obj_episode_range"]))]
    count = math.prod(len(axis) for axis in axes)
    if not count:
        raise ValueError("Official reset grid is empty")
    selected, remainder = [], index % count
    for axis in reversed(axes):
        selected.append(axis[remainder % len(axis)])
        remainder //= len(axis)
    selected.reverse()
    options = {"robot_init_options": {"init_xy": selected[:2], "init_rot_quat": selected[2]}}
    options["obj_init_options"] = ({"init_xy": selected[3:5]} if grid["obj_variation_mode"] == "xy"
                                   else {"episode_id": selected[3]})
    return options, index % count, count


def source_identity(source_path=None):
    identity = verified_source("simpler", source_path)
    source = Path(identity["source_path"])
    native = source / "ManiSkill2_real2sim"
    revision = subprocess.check_output(["git", "-C", str(native), "rev-parse", "HEAD"], text=True, timeout=30, env=allowed_environment()).strip()
    if revision != identity["native_revision"]:
        raise RuntimeError("SimplerEnv native ManiSkill2 submodule revision differs")
    required = ["data/hab2_bench_assets/stages/google_pick_coke_can_1_v4.glb",
                "data/hab2_bench_assets/stages/bridge_table_1_v1.glb"]
    for relative in required:
        path = native / relative
        if not path.is_file() or path.stat().st_size < 1000:
            raise RuntimeError(f"Missing native Simpler scene asset: {path}; run scripts/setup/setup_simpler.sh")
    for relative in ("data/custom", "data/real_inpainting", "mani_skill2_real2sim/assets"):
        if not any(p.is_file() and p.stat().st_size > 1000 for p in (native / relative).rglob("*")):
            raise RuntimeError(f"Missing native Simpler object/robot/overlay assets: {relative}")
    return identity


def _activate(source):
    sys.path.insert(0, str(source / "ManiSkill2_real2sim"))
    sys.path.insert(0, str(source))
    os.environ["MS2_REAL2SIM_ASSET_DIR"] = str(source / "ManiSkill2_real2sim/data")
    import simpler_env
    import mani_skill2_real2sim
    if Path(simpler_env.__file__).resolve() != source / "simpler_env/__init__.py":
        raise RuntimeError("Imported SimplerEnv does not match the pinned source")
    if Path(mani_skill2_real2sim.__file__).resolve() != source / "ManiSkill2_real2sim/mani_skill2_real2sim/__init__.py":
        raise RuntimeError("Imported ManiSkill2 real2sim does not match the pinned source")


def runtime_status(python, source_path=None):
    try:
        identity = source_identity(source_path)
        devices = require_nvidia_gpu()
        _activate(Path(identity["source_path"]))
        import gymnasium as gym
        tasks = {t["id"]: {"available": t["native_id"] in gym.registry,
                  "reason": "" if t["native_id"] in gym.registry else "Native scene is not registered",
                  "validation_status": "not_run"} for t in catalog("simpler")["tasks"]}
        return {"reason": "", "tasks": tasks, "source": identity, "gpu_devices": devices, "render_execution_validated": False,
                "validation_scope": "Pinned sources, tracked assets and native registrations; no claim of full policy benchmark completion."}
    except Exception as exc:
        return {"reason": f"{type(exc).__name__}: {exc}", "tasks": {}}


def run(spec, emit, record, *, media=None):
    task = selected_task("simpler", spec, "sapien")
    preset = protocol_preset(spec.get("simpler_preset"), task)
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    identity = source_identity(spec.get("source_path"))
    _activate(Path(identity["source_path"]))
    import gymnasium as gym
    import numpy as np
    kwargs = copy.deepcopy(preset["env_kwargs"] if preset else task["env_kwargs"])
    kwargs.update(obs_mode="rgbd", prepackaged_config=task["prepackaged_config"] and preset is None)
    if preset:
        from simpler_env.utils.env.env_builder import get_robot_control_mode
        kwargs["control_mode"] = get_robot_control_mode(kwargs["robot"], "environment_check")
        kwargs["max_episode_steps"] = preset["max_episode_steps"]
        if kwargs.get("rgb_overlay_path"):
            kwargs["rgb_overlay_path"] = str(Path(identity["source_path"]) / kwargs["rgb_overlay_path"])
        if spec.get("robot_id") not in {None, kwargs["robot"]} or spec.get("control_mode") not in {None, kwargs["control_mode"]}:
            raise ValueError("Official protocol presets fix robot and control mode")
    if spec.get("robot_id"):
        if task["prepackaged_config"] and not preset:
            raise ValueError("Visual matching presets fix the native robot; select a native scene variant for robot overrides")
        kwargs["robot"] = spec["robot_id"]
    if spec.get("control_mode"):
        kwargs["control_mode"] = spec["control_mode"]
    # Bypass upstream make()'s mutable global kwargs to avoid one run altering another preset.
    env = gym.make(task["native_id"], **kwargs)
    rendering = media is not None and media.enabled
    episodes, trajectory = [], []
    def capture(obs, step, dt):
        if rendering and media.should_capture(step * dt):
            from simpler_env.utils.env.observation_utils import get_image_from_maniskill2_obs_dict
            camera_name = preset.get("observation_camera") if preset else None
            frame = get_image_from_maniskill2_obs_dict(env.unwrapped, obs, camera_name=camera_name)
            media.capture(np.asarray(frame), step=step, simulation_time=step * dt)
    try:
        dt = 1 / float(env.unwrapped.control_freq)
        for episode in range(spec["episodes"]):
            seed = spec["seed"] + episode
            # Official alternate-camera scenes require a mapping, even when no
            # explicit reset override is requested.
            reset_options, grid_index, grid_count = protocol_reset(preset["reset_grid"], seed) if preset else ({}, None, None)
            # Upstream may replace reset dictionary values with numpy arrays.
            obs, info = env.reset(seed=seed, options=copy.deepcopy(reset_options))
            env.action_space.seed(seed)
            record(trajectory, episode, 0, env.unwrapped.agent.robot.get_qpos())
            if rendering:
                media.start_episode(episode + 1)
                capture(obs, 0, dt)
            total, success = 0.0, False
            terminated = truncated = False
            for step in range(1, spec["max_steps"] + 1):
                action = env.action_space.sample() if spec["policy"] == "random" else np.zeros(env.action_space.shape, dtype=env.action_space.dtype)
                obs, reward, terminated, native_truncated, info = env.step(action)
                total += float(reward)
                if not math.isfinite(total):
                    raise RuntimeError("Non-finite SimplerEnv reward")
                if "success" not in info:
                    raise RuntimeError("Native SimplerEnv did not supply its success predicate")
                success = success or bool(info["success"])
                truncated = bool(native_truncated) or step >= spec["max_steps"]
                record(trajectory, episode, step, env.unwrapped.agent.robot.get_qpos())
                capture(obs, step, dt)
                if step % max(1, spec["max_steps"] // 20) == 0 or terminated or truncated:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step,
                         max_steps=spec["max_steps"], progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if terminated or truncated:
                    break
            item = {"episode": episode + 1, "seed": seed, "reward": total, "steps": step,
                    "success": success, "success_at_end": bool(info["success"]),
                    "terminated": bool(terminated), "truncated": bool(truncated)}
            if preset:
                item.update(protocol_grid_index=grid_index, protocol_grid_count=grid_count, reset_options=reset_options)
            episodes.append(item)
            emit("episode", **item)
            if rendering:
                media.end_episode()
    finally:
        env.close()
    return episodes, trajectory, versions("simpler-env", "mani-skill2-real2sim", "sapien", "gymnasium", "numpy"), {
        "source": identity, "native_environment": task["native_id"], "suite": task["suite"],
        "preset_kwargs": preset["env_kwargs"] if preset else task["env_kwargs"], "prepackaged_config": task["prepackaged_config"] and preset is None,
        "protocol_preset": preset,
        "success_definition": "Native info.success observed at any action step; random/zero environment check only.",
        "eligible_for_comparison": False,
        "protocol_note": "A preset reproduces its official environment settings; episodes select reset-grid indices cyclically from seed. Random/zero checks are not a complete policy evaluation."}
