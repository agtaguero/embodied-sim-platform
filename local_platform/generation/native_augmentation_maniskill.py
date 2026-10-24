"""Source-conditioned Panda FK/IK retargeting; never invokes a task expert."""
from __future__ import annotations

import copy
import importlib.metadata
import os

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from .native_maniskill import _runtime_paths, observation_frame
from .native_augmentation import (ADAPTER, TASKS, lineage, load_source, offsets,
                                  restore_state, retarget_positions, segments)


def generate(spec, output_dir, emit):
    recipe, request = spec["recipe"], spec["request"]
    task_id = recipe["task_id"]
    if (task_id not in TASKS or recipe.get("method") != "DEMO_AUGMENT"
            or recipe.get("robot_id") != "panda" or recipe.get("control_mode") != "pd_joint_pos"):
        raise ValueError("No registered native augmentation adapter for this binding")
    if importlib.metadata.version("mani-skill") != "3.0.1":
        raise RuntimeError("Native augmentation requires fixed ManiSkill 3.0.1")
    asset_root, cache_root = _runtime_paths(spec["execution"])
    os.environ["MS_ASSET_DIR"] = str(asset_root)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_root / "matplotlib"))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import sapien
    import torch
    from mani_skill.examples.motionplanning.panda.motionplanner import PandaArmMotionPlanningSolver
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, missing_assets, _verify_native_task

    torch.set_num_threads(1)
    task = task_metadata(task_id)
    _verify_native_task(task, REGISTERED_ENVS[task_id])
    if missing_assets(task, asset_root, "panda"):
        raise RuntimeError("Missing installed native augmentation assets")
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError("Missing installed ManiSkill generation asset: " + str(message))
    download_asset.prompt_yes_no = reject_download

    def run_candidate(index, seed, deadline, remaining_bytes):
        metadata, source = load_source(spec, index)
        env = None
        buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
        try:
            env = gym.make(task_id, num_envs=1, obs_mode="rgb", control_mode="pd_joint_pos",
                           reward_mode=task["default_reward_mode"], sim_backend="physx_cpu",
                           render_backend="gpu", render_mode=None, robot_uids="panda",
                           sensor_configs={"width": 128, "height": 128, "shader_pack": "minimal"},
                           max_episode_steps=int(request["max_steps"]))
            env.reset(seed=seed)
            native = env.unwrapped
            restoration = restore_state(native, source)
            object_name, goal_name = TASKS[task_id]
            obj = native.obj if task_id == "PushCube-v1" else native.cube
            goal = native.goal_region if task_id == "PushCube-v1" else native.goal_site
            object_offset, goal_offset = offsets(seed, task_id)
            initial_object, initial_goal = array(obj.pose.raw_pose)[0], array(goal.pose.raw_pose)[0]
            obj.set_pose(sapien.Pose(initial_object[:3] + object_offset, initial_object[3:]))
            goal.set_pose(sapien.Pose(initial_goal[:3] + goal_offset, initial_goal[3:]))
            if bool(scalar(native.evaluate()["success"])):
                raise CandidateStop("initial_state_success")
            solver = PandaArmMotionPlanningSolver(env, base_pose=native.agent.robot.pose,
                                                  vis=False, debug=False, print_env_info=False)
            planner = solver.planner
            base = sapien.Pose(array(native.agent.robot.pose.p)[0], array(native.agent.robot.pose.q)[0])
            base_inverse = base.inv()
            tcp_index = planner.link_name_2_idx["panda_hand_tcp"]
            source_actions = source["command__environment_action"]
            poses = []
            for frame_index, command in enumerate(source_actions):
                buffer.check()
                qpos = source["obs__qpos"][frame_index].copy()
                qpos[:7] = command[:7]
                planner.pinocchio_model.compute_forward_kinematics(qpos)
                pose = planner.pinocchio_model.get_link_pose(tcp_index)
                pose = base * sapien.Pose(pose[:3], pose[3:])
                poses.append(np.r_[pose.p, pose.q])
            poses = np.asarray(poses)
            phase, segment_list = segments(task_id, source)
            targets = retarget_positions(poses, phase, segment_list, object_offset, goal_offset)
            def capture(obs):
                return {**observation_frame(env, obs),
                        "state__tcp_pose_world_wxyz": array(native.agent.tcp.pose.raw_pose)[0],
                        "state__object_pose_world_wxyz": array(obj.pose.raw_pose)[0],
                        "state__goal_pose_world_wxyz": array(goal.pose.raw_pose)[0]}
            buffer.reset(capture(native.get_obs()))
            last_q = source["obs__qpos"][0].copy()
            max_ik_error = 0.
            success = False
            # Retain the complete source command sequence; only bounded final settling repeats.
            for step in range(len(source_actions) + 20):
                buffer.check()
                source_index = min(step, len(source_actions) - 1)
                target = targets[source_index]
                local = base_inverse * sapien.Pose(target[:3], target[3:])
                local_vector = np.r_[local.p, local.q]
                status, solutions = planner.IK(local_vector, last_q, n_init_qpos=1, threshold=1e-4)
                if status != "Success":
                    raise CandidateStop("source_target_ik_failed")
                qpos = min(solutions, key=lambda q: np.linalg.norm(q[:7] - last_q[:7]))
                if np.max(np.abs(qpos[:7] - last_q[:7])) > .25:
                    raise CandidateStop("source_target_joint_discontinuity")
                planner.pinocchio_model.compute_forward_kinematics(qpos)
                actual = planner.pinocchio_model.get_link_pose(tcp_index)
                max_ik_error = max(max_ik_error, float(np.linalg.norm(actual[:3] - local_vector[:3])))
                action = np.r_[qpos[:7], source_actions[source_index, -1]].astype(np.float32)
                space = native.single_action_space
                if np.any(action < space.low - 1e-5) or np.any(action > space.high + 1e-5):
                    raise CandidateStop("command_out_of_bounds")
                obs, reward, terminated, truncated, info = env.step(action)
                success = bool(scalar(info.get("success", False)))
                buffer.append({"command__environment_action": action,
                               "command__ee_target_world_wxyz": target.astype(np.float32),
                               "command__source_ee_target_world_wxyz": poses[source_index].astype(np.float32),
                               "command__gripper": action[-1:],
                               "command__source_index": np.asarray([source_index], dtype=np.int32),
                               "command__phase": phase[source_index:source_index + 1]},
                              capture(obs), float(scalar(reward)), bool(scalar(terminated)) or success,
                              bool(scalar(truncated)) and not success,
                              round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
                if success:
                    break
                if bool(scalar(terminated)) or bool(scalar(truncated)):
                    raise CandidateStop("native_horizon")
                last_q = qpos.copy()
            if not success:
                raise CandidateStop("native_task_failure")
            profile = copy.deepcopy(metadata["profile"])
            profile.update(augmentation_adapter=ADAPTER,
                           semantic_actors={"object": object_name, "goal": goal_name},
                           native_state_tree=restoration["leaf_paths"],
                           source_target_derivation="Panda FK of recorded absolute joint commands; no task expert executed",
                           augmentation_sampling="object and goal XY translations only; original orientation retained")
            profile["command_fields"].update({
                "ee_target_world_wxyz": {"frame": "world", "position_units": "m", "quaternion": "wxyz", "meaning": "IK requested TCP pose"},
                "source_ee_target_world_wxyz": {"frame": "world", "meaning": "FK-derived source TCP target before translation"},
                "phase": {"mapping": {str(i): item[2] for i, item in enumerate(segment_list)}},
                "source_index": {"meaning": "zero-based source transition index; final settling repeats last"},
                "gripper": {"units": "normalized_-1_1"}})
            provenance = {**lineage(spec, metadata), "provider": recipe["provider"], "runtime_version": "3.0.1",
                          "backend_id": "sapien", "robot_id": "panda", "control_mode": "pd_joint_pos",
                          "augmentation_adapter": ADAPTER, "source_semantics": "explicit FK derivation from registered native command schema",
                          "source_segments": [{"start": start, "stop": stop, "reference": ref} for start, stop, ref in segment_list],
                          "object_translation_m": object_offset.tolist(), "goal_translation_m": goal_offset.tolist(),
                          "source_state_restoration": restoration, "ik_max_position_error_m": max_ik_error,
                          "task_expert_executed": False,
                          "initialization": "candidate native reset(seed), exact source physics/controller restore, seeded XY object/goal translation"}
            quality = {"native_success": True, "native_success_definition": "ManiSkill evaluate/info.success",
                       "initial_state_success": False, "complete_episode": True, "finite": True,
                       "reward_available": True, "steps": buffer.steps}
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
