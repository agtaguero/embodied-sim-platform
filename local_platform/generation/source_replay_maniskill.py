"""Action replay of fixed official ManiSkill demonstrations, not augmentation."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from .maniskill_shared.common import observation_frame
from .source_replay import selected_episode, verify_source
from .source_replay_maniskill_layouts import command_profile, native_robots, source_layout, validate_native_space


def first_state(group):
    return {key: first_state(value) if hasattr(value, "keys") else np.asarray(value[0])
            for key, value in group.items()}


def generate(spec, output_dir, emit):
    source = verify_source(spec)
    if importlib.metadata.version("mani-skill") != "3.0.1":
        raise ValueError("Official source replay requires ManiSkill 3.0.1")
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    fixed = source["source"]
    layout = source_layout(fixed)
    os.environ["MS_ASSET_DIR"] = execution["asset_root"]
    os.environ.setdefault("MPLCONFIGDIR", str(Path(execution["cache_root"]) / "matplotlib"))
    import gymnasium as gym
    import h5py
    import mani_skill.envs  # noqa: F401
    from mani_skill import PACKAGE_ASSET_DIR
    from mani_skill.agents.registration import REGISTERED_AGENTS
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, missing_assets, _verify_native_task, _enable_gpu_physics
    torch.set_num_threads(assigned_cpu_threads())
    if (Path(PACKAGE_ASSET_DIR).resolve() != Path(execution["source_robot_assets"]["package_asset_root"]) or
            Path(execution["asset_root"]).resolve() != Path(execution["source_robot_assets"]["asset_root"])):
        raise ValueError("Native robot asset paths differ from the frozen source runtime")
    actual_urdfs = {robot: str(Path(REGISTERED_AGENTS[robot].agent_cls.urdf_path).resolve())
                    for robot in native_robots(fixed)}
    if actual_urdfs != execution["source_robot_assets"]["urdf_paths"]:
        raise ValueError("Native robot URDF selection differs from the frozen source runtime")
    task = task_metadata(recipe["task_id"])
    _verify_native_task(task, REGISTERED_ENVS[recipe["task_id"]])
    if task["default_robot"] != layout["robot_uids"]:
        raise ValueError("Native task default robot differs from the frozen source embodiment")
    missing = sorted({asset for robot in native_robots(fixed)
                      for asset in missing_assets(task, Path(execution["asset_root"]), robot)})
    if missing:
        raise ValueError("Missing source replay assets: " + ", ".join(missing))
    _enable_gpu_physics(Path(execution["asset_root"]))
    previous_prompt = download_asset.prompt_yes_no

    def reject_download(message):
        raise RuntimeError("Source replay cannot download runtime assets: " + str(message))

    download_asset.prompt_yes_no = reject_download

    def run_candidate(index, seed, deadline, remaining_bytes):
        episode = selected_episode(spec, index)
        buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
        env = None
        try:
            with h5py.File(Path(source["directory"]) / "trajectory.h5", "r") as data:
                group = data[episode["key"]]
                actions = np.asarray(group["actions"])
                initial = first_state(group["env_states"])
            env = gym.make(recipe["task_id"], num_envs=1, obs_mode="rgb", control_mode=recipe["control_mode"],
                           robot_uids=tuple(layout["robot_uids"]) if layout["agent_keys"] else layout["robot_uids"],
                           reward_mode=task["default_reward_mode"],
                           sim_backend="physx_cuda", render_backend="gpu", render_mode=None,
                           sensor_configs={"width": 128, "height": 128, "shader_pack": "minimal"},
                           max_episode_steps=request["max_steps"])
            native = env.unwrapped
            validate_native_space(native.single_action_space, layout)
            if native.agent.control_mode != layout["episode_control_mode"]:
                raise ValueError("Native agent controllers differ from the frozen source layout")
            if layout["agent_keys"]:
                from mani_skill.utils.wrappers.flatten import FlattenActionSpaceWrapper
                env = FlattenActionSpaceWrapper(env)
            env.reset(seed=episode["seed"])
            # Set once. Forcing recorded states after each action would conceal failed physics.
            native.set_state_dict(initial)
            obs = native.get_obs()
            if bool(scalar(native.evaluate().get("success", False))):
                raise CandidateStop("initial_state_success")
            buffer.reset(observation_frame(env, obs))
            success = False
            out_of_range = 0
            for raw in actions:
                buffer.check()
                command = array(raw)
                if command.shape != (layout["dimension"],):
                    raise ValueError("Source action shape differs from the bound native controller")
                # Official RL sources include Gaussian outputs outside [-1,1]. Submit
                # the exact stored command; the pinned native controller clips/scales
                # it, as it did during source collection. Never silently rewrite it.
                out_of_range += int(np.any(np.abs(command) > 1))
                obs, reward, terminated, truncated, info = env.step(command)
                success = bool(scalar(info.get("success", False)))
                terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
                buffer.append({"command__environment_action": command}, observation_frame(env, obs),
                              float(scalar(reward)), terminated or success, truncated and not success,
                              round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
                if success:
                    break
                if terminated or truncated:
                    raise CandidateStop("native_terminated" if terminated else "native_horizon")
            if not success:
                raise CandidateStop("source_actions_exhausted_without_native_success")
            profile = {"benchmark_id": "maniskill", "backend_id": "sapien", "robot_id": recipe["robot_id"],
                       "native_robot_uids": layout["robot_uids"],
                       "control_mode": recipe["control_mode"], "control_frequency_hz": float(native.control_freq),
                       "physics_frequency_hz": float(native.sim_freq), "observation_mode": "rgb+proprioception",
                       "camera_resolution": [128, 128],
                       "command_fields": {"environment_action": command_profile(fixed, layout)},
                       "state_fields_scope": "privileged get_state_dict, excluded from policy observations",
                       "end_condition": "first current native success; complete terminal frame retained"}
            quality = {"native_success": True, "native_success_definition": "ManiSkill evaluate/info.success",
                       "steps": buffer.steps, "complete_episode": True, "finite": True,
                       "reward_available": True, "initial_state_success": False}
            provenance = {"provider": "maniskill_source_replay", "source_id": source["source"]["id"],
                          "source_sha256": source["source"]["sha256"], "source_episode": episode["key"],
                          "source_seed": episode["seed"], "source_steps": len(actions),
                          "source_controller_clipped_transitions": out_of_range,
                          "source_action_layout": layout["id"], "source_native_agent_order": layout["agent_keys"],
                          "initialization": source["source"]["reset_policy"],
                          "generation_method": "SOURCE_REPLAY", "scene_augmentation": False,
                          "replay_sim_backend": "physx_cuda", "source_sim_backend": "physx_cuda",
                          "state_forcing_after_initialization": False}
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
