"""Dense source trajectory retargeting for native RoboTwin stack_blocks_two."""
from __future__ import annotations

import copy
import hashlib
import importlib
import os
from pathlib import Path

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop, isolated_seed
from .native_augmentation import lineage
from .native_robotwin import (_activate, _setup_demo, _unstable_error_type, drive_command, observation_frame, RecordingScene,
                              require_unsolved_initial_state, robot_entities)
from .robotwin_augmentation import (ADAPTER, END_CONDITION, TASK, compare_checkpoint, compare_initial, dense_commands, home_blend,
                                   load_source, scene_translation, source_segments)
from .robotwin_augmentation_kinematics import Kinematics, pose_vector


def _apply_drive(entities, command):
    offset = 0
    for entity in entities:
        joints = entity.get_active_joints()
        for index, joint in enumerate(joints, start=offset):
            joint.set_drive_target(command["joint_drive_position"][index])
            joint.set_drive_velocity_target(command["joint_drive_velocity"][index])
        entity.set_qf(command["feedforward_force"][offset:offset + len(joints)])
        offset += len(joints)


def generate(spec, output_dir, emit):
    from local_platform.runners.robotwin import source_identity, asset_reason, _configuration
    from local_platform.runners.robocasa import catalog
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    if (recipe.get("task_id") != TASK or recipe.get("method") != "DEMO_AUGMENT"
            or recipe.get("robotwin_task_config") != "clean" or recipe.get("robot_id") != "aloha-agilex"
            or recipe.get("control_mode") != "native_dense_joint_position_velocity"):
        raise ValueError("No registered RoboTwin augmentation adapter for this task/binding")
    identity = source_identity(execution["source_path"])
    source_path = Path(identity["source_path"]).resolve()
    task = next(item for item in catalog("robotwin")["tasks"] if item["id"] == TASK)
    reason = asset_reason(source_path, task, "clean")
    if reason:
        raise RuntimeError(reason)
    old_cwd = Path.cwd()
    os.chdir(source_path)
    try:
        _activate(source_path, Path(execution["cache_root"]))
        import torch
        import sapien.core as sapien
        if not torch.cuda.is_available():
            raise RuntimeError("Native RoboTwin scene setup requires its installed CUDA runtime")
        args, robot = _configuration(source_path, {"task": TASK, "robot_id": "aloha-agilex",
                                                  "robotwin_task_config": "clean", "control_mode": "qpos"})
        args.update(eval_mode=False, need_plan=True, save_data=False, collect_data=False, save_freq=None,
                    save_path=str(Path(output_dir).resolve() / "native-scratch"))
        native_class = getattr(importlib.import_module("envs." + TASK), TASK)
        unstable_error = _unstable_error_type(source_path)

        def run_candidate(index, seed, deadline, remaining_bytes):
            metadata, arrays = load_source(spec, index)
            if any(metadata["provenance"]["source"].get(key) != identity.get(key)
                   for key in ("revision", "registry_sha256", "assets")):
                raise ValueError("RoboTwin source demonstration belongs to a different native installation")
            dense, indices = dense_commands(arrays)
            env = None
            buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
            try:
                env = native_class()
                # Original recordings lack object velocities. Reconstruct their
                # fixed-seed native setup; do not invent missing hidden state.
                with isolated_seed(metadata["provenance"]["seed"], torch):
                    _setup_demo(env, unstable_error, emit, index,
                                now_ep_num=metadata["provenance"]["candidate_index"],
                                seed=metadata["provenance"]["seed"], is_test=False, **copy.deepcopy(args))
                buffer.check()
                require_unsolved_initial_state(env)
                entities, actors = robot_entities(env.robot), list(env.scene.get_all_actors())
                order = [f"entity{entity_index}:{joint.get_name()}" for entity_index, entity in enumerate(entities)
                         for joint in entity.get_active_joints()]
                actor_order = [f"{i}:{actor.get_name()}" for i, actor in enumerate(actors)]
                if order != metadata["profile"]["joint_order"] or actor_order != metadata["profile"]["state_actor_order"]:
                    raise ValueError("RoboTwin seeded native joint/actor ordering changed")
                basic_capture = lambda: observation_frame(env, entities, actors)
                initial_errors = compare_initial(metadata["profile"], arrays, basic_capture())
                blocks = [env.block1.actor, env.block2.actor]
                # Binding uses registered task object handles, not duplicate box names.
                block_indices = [actors.index(block) for block in blocks]
                object_sides = [0 if block.get_pose().p[0] < 0 else 1 for block in blocks]
                phases, grips, spans = source_segments(dense, order, object_sides)
                bodies = [block.find_component_by_type(sapien.physx.PhysxRigidDynamicComponent) for block in blocks]
                if any(body is None for body in bodies):
                    raise ValueError("Registered block objects lack native rigid-body state")
                def checkpoint_state():
                    observed = basic_capture()
                    return {**{key: observed[key] for key in ("obs__joint_position", "obs__joint_velocity",
                              "state__actor_pose_wxyz", "state__robot_base_pose_wxyz")}, **drive_command(entities),
                            "object_velocity": np.asarray([np.r_[body.linear_velocity, body.angular_velocity] for body in bodies]),
                            "gripper_cache": np.asarray([env.robot.left_gripper_val, env.robot.right_gripper_val])}
                checkpoint_before = checkpoint_state()
                snapshot = env.scene.physx_system.pack()
                original_drive = drive_command(entities)
                python_gripper = (env.robot.left_gripper_val, env.robot.right_gripper_val)
                phase_fields = ("left_cnt", "right_cnt", "take_action_cnt", "plan_success", "eval_success",
                                "left_joint_path", "right_joint_path", "stage_success_tag")
                python_phase = {key: copy.deepcopy(getattr(env, key)) for key in phase_fields}
                kin = Kinematics(env.robot, sapien)
                fk_error = kin.verify_native_tcp(arrays["obs__joint_position"])
                env.scene.physx_system.unpack(snapshot)
                _apply_drive(entities, original_drive)
                env.robot.left_gripper_val, env.robot.right_gripper_val = python_gripper
                for key, value in python_phase.items():
                    setattr(env, key, value)
                compare_initial(metadata["profile"], arrays, basic_capture())
                restore_errors = compare_checkpoint(checkpoint_before, checkpoint_state())
                delta = scene_translation(seed)
                for block in blocks:
                    pose = block.get_pose()
                    block.set_pose(sapien.Pose(pose.p + delta, pose.q))
                goal = arrays["state__actor_pose_wxyz"][-1, block_indices[0]].copy()
                goal[:3] += delta
                def capture():
                    command = drive_command(entities)
                    return {**basic_capture(),
                            "state__object_pose_world_wxyz": np.stack([pose_vector(block.get_pose()) for block in blocks]),
                            "state__object_velocity_world": np.asarray([np.r_[body.linear_velocity, body.angular_velocity] for body in bodies], np.float32),
                            "state__tcp_pose_world_wxyz": np.asarray([env.robot.get_left_tcp_pose(), env.robot.get_right_tcp_pose()], np.float32),
                            "state__stack_reference_world_wxyz": goal,
                            "state__drive_position": command["joint_drive_position"],
                            "state__drive_velocity": command["joint_drive_velocity"],
                            "state__feedforward_force": command["feedforward_force"]}
                buffer.reset(capture())
                extra = {}
                scene = RecordingScene(env.scene, buffer, lambda: {**drive_command(entities), **extra}, capture, stride=15)
                env.scene = scene
                home = kin.forward(dense["joint_drive_position"][0])
                previous_delta = np.zeros(38)
                previous_command = dense["joint_drive_position"][0]
                arms = [arm["indices"] for arm in kin.arms]
                arm_indices = np.concatenate(arms)
                bounds = [env._arm_joint_bounds(getattr(env.robot, side + "_arm_joints")) for side in ("left", "right")]
                recorded_positions = []
                max_ik_error = 0.
                for step in range(len(indices)):
                    buffer.check()
                    source_q = dense["joint_drive_position"][step]
                    source_tcp = kin.forward(source_q)
                    weights = [home_blend(pose.p, initial.p) for pose, initial in zip(source_tcp, home)]
                    targets = [sapien.Pose(pose.p + weight * delta, pose.q) for pose, weight in zip(source_tcp, weights)]
                    qpos, ik_error = kin.inverse(source_q, targets, weights)
                    max_ik_error = max(max_ik_error, ik_error)
                    for ids, bound in zip(arms, bounds):
                        if np.any(qpos[ids] < bound[:, 0] - 1e-6) or np.any(qpos[ids] > bound[:, 1] + 1e-6):
                            raise CandidateStop("retarget_joint_limit_violation")
                    if np.max(np.abs(qpos[arm_indices] - previous_command[arm_indices])) > .12:
                        raise CandidateStop("retarget_joint_discontinuity")
                    correction = qpos - source_q
                    velocity = dense["joint_drive_velocity"][step].copy()
                    velocity[arm_indices] += (correction[arm_indices] - previous_delta[arm_indices]) / float(scene.get_timestep())
                    if np.max(np.abs(velocity[arm_indices])) > 5.:
                        raise CandidateStop("retarget_velocity_limit")
                    command = {"joint_drive_position": qpos, "joint_drive_velocity": velocity,
                               "feedforward_force": np.concatenate([entity.compute_passive_force(gravity=True, coriolis_and_centrifugal=True) for entity in entities])}
                    _apply_drive(entities, command)
                    env.robot.left_gripper_val, env.robot.right_gripper_val = grips[step].tolist()
                    extra = {"source_joint_drive_position": source_q.astype(np.float32),
                             "source_joint_drive_velocity": dense["joint_drive_velocity"][step],
                             "source_feedforward_force": dense["feedforward_force"][step],
                             "source_ee_target_world_wxyz": np.stack([pose_vector(pose) for pose in source_tcp]),
                             "ee_target_world_wxyz": np.stack([pose_vector(pose) for pose in targets]),
                             "source_index": indices[step], "phase": np.asarray([phases[step]], np.int32),
                             "gripper_normalized": grips[step].astype(np.float32),
                             "reference_blend": np.asarray(weights, np.float32)}
                    scene.step()
                    recorded_positions.append(qpos[arm_indices].copy())
                    previous_delta, previous_command = correction, qpos
                scene.flush()
                env.left_joint_path = [{"position": np.asarray(recorded_positions)[:, :6]}]
                env.right_joint_path = [{"position": np.asarray(recorded_positions)[:, 6:]}]
                legal, excess = env.planned_joints_legal()
                if not legal or not bool(env.plan_success) or not bool(env.check_success()):
                    raise CandidateStop("native_task_failure" if legal else "planned_joint_limit_violation")
                profile = copy.deepcopy(metadata["profile"])
                profile.update(augmentation_adapter=ADAPTER, end_condition=END_CONDITION,
                               semantic_actors={"block1": block_indices[0], "block2": block_indices[1]},
                               tcp_frame=kin.profile(), source_target_derivation="FK of all recorded physics-step drive requests",
                               augmentation_sampling="common block/stack-frame XY translation, orientations fixed",
                               state_restore_scope="same-seed native setup checked against recorded state; object velocities newly captured, not invented from source")
                for key, value in extra.items():
                    profile["command_fields"][key] = {"chunk_shape": [15, *value.shape], "meaning": {
                        "source_index": "source observation-window index and physics-substep index",
                        "phase": "source gripper request phase; not a contact sensor label",
                        "reference_blend": "smooth source home-to-object reference translation weight",
                    }.get(key, "source-derived dense physics-step augmentation evidence")}
                profile["phase_labels"] = {str(i): label for i, (_, _, label) in enumerate(spans)}
                provenance = {**lineage(spec, metadata), "provider": recipe["provider"], "source": identity,
                              "sampling_preset": "clean", "augmentation_adapter": ADAPTER, "task_expert_executed": False,
                              "scene_translation_m": delta.tolist(), "source_semantic_binding": "registered native env.block1/2 actor handles after verified seed reconstruction",
                              "source_initial_state_errors": initial_errors, "checkpoint_restoration_errors": restore_errors,
                              "checkpoint_sha256": hashlib.sha256(snapshot).hexdigest(), "checkpoint_size_bytes": len(snapshot),
                              "checkpoint_scope": "same live scene PhysX pack/unpack; all drive requests/qf, gripper cache and task Python phase explicitly restored and checked",
                              "checkpoint_python_phase": python_phase,
                              "source_setup_seed": metadata["provenance"]["seed"], "scenario_seed": seed,
                              "fk_native_tcp_max_error": fk_error, "ik_max_pose_error": max_ik_error,
                              "source_segments": [{"start": start, "stop": stop, "label": label} for start, stop, label in spans],
                              "initialization": "native original-source seed reconstruction; matching observable initial state; new bounded object/stack XY translation",
                              "command_capture": "all native joints drive position, velocity and passive force before every physics step; original dense requests retained separately"}
                quality = {"native_success": True, "complete_episode": True, "finite": True, "initial_state_success": False,
                           "native_success_definition": "plan_success AND check_success AND planned_joints_legal",
                           "steps": buffer.steps, "physics_steps": scene.physics_steps, "planned_joint_max_excess": float(excess),
                           "reward_available": False}
                return buffer.finish(), profile, quality, provenance
            finally:
                if env is not None and hasattr(env, "scene"):
                    env.close_env(clear_cache=True)
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        os.chdir(old_cwd)
