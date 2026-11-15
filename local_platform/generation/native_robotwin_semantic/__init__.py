"""Two randomized experts with explicit task-owned actor and gripper-cache state.

The native expert/physics/control recorder is unchanged.  A small private copy
of generate keeps this recording contract isolated from existing providers.
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import time

from ..native import CandidateStop, EpisodeBuffer, generation_loop
from ..robotwin_shared.expert import (RecordingScene, _activate, _setup_demo, _unstable_error_type, drive_command,
                              robot_entities)

from .contract import PROVIDER, SCHEMA, TASK_ROLES as TASK_ROLES, validate_recipe
from .state import SemanticState

def generate(spec, output_dir, emit):
    validate_recipe(spec["recipe"])
    from local_platform.generation.robotwin_generation_assets import guarded_generate
    return guarded_generate(spec, output_dir, emit, _generate)

def _generate(spec, output_dir, emit):
    from local_platform.runners.robotwin import source_identity, asset_reason, _configuration
    from local_platform.runners.robocasa import catalog

    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    validate_recipe(recipe)
    if recipe.get("method") != "SCRIPT_PLANNER":
        raise ValueError("RoboTwin provider only executes registered native scripted experts")
    if recipe.get("control_mode") not in {"native_dense_joint_position_velocity", "native_expert"}:
        raise ValueError("RoboTwin expert output requires a native dense command profile")
    task = next((item for item in catalog("robotwin")["tasks"] if item["id"] == recipe["task_id"]), None)
    if task is None:
        raise ValueError("unregistered RoboTwin task expert")
    identity = source_identity(execution["source_path"])
    source = Path(identity["source_path"]).resolve()
    kind = recipe.get("robotwin_task_config", recipe.get("sampling_preset", "clean"))
    reason = asset_reason(source, task, kind)
    if reason:
        raise RuntimeError(reason)
    runtime_root = Path(execution.get("runtime_root", Path(__file__).resolve().parents[3]))
    cache = Path(execution.get("cache_root", runtime_root / ".cache"))
    previous_cwd = Path.cwd()
    os.chdir(source)
    try:
        _activate(source, cache)
        import torch
        import sapien.core as sapien
        if not torch.cuda.is_available():
            raise RuntimeError("RoboTwin expert planning requires CUDA")
        args, robot = _configuration(source, {"task": task["id"], "robot_id": recipe.get("robot_id"),
                                             "robotwin_task_config": kind, "control_mode": "qpos"})
        args.update(eval_mode=False, need_plan=True, save_data=False, collect_data=False, save_freq=None,
                    save_path=str(Path(output_dir).resolve() / "native-scratch"))
        native_class = getattr(importlib.import_module("envs." + task["native_id"]), task["native_id"])
        unstable_error = _unstable_error_type(source)

        def run_candidate(index, seed, deadline, remaining_bytes):
            env = None
            buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
            try:
                env = native_class()
                _setup_demo(env, unstable_error, emit, index,
                            now_ep_num=index, seed=seed, is_test=False, **args)
                if time.monotonic() >= deadline:
                    raise CandidateStop("wall_time_budget")
                entities = robot_entities(env.robot)
                actors = list(env.scene.get_all_actors())
                semantic = SemanticState(env, recipe["task_id"], entities, actors)
                capture = semantic.capture
                buffer.reset(capture())
                initial = semantic.endpoint(buffer.frames[0], 0, 0)
                if initial["native_success"]:
                    raise CandidateStop("initial_state_success")
                def command():
                    semantic.verify()
                    semantic.cache()
                    return drive_command(entities)
                scene = RecordingScene(env.scene, buffer, command, capture, stride=15)
                env.scene = scene
                env.play_once()
                scene.flush()
                if not bool(env.plan_success):
                    raise CandidateStop("motion_plan_failed")
                final = semantic.endpoint(buffer.frames[-1], buffer.steps, buffer.times[-1])
                if not final["native_success"]:
                    raise CandidateStop("native_task_failure")
                legal, excess = env.planned_joints_legal()
                if not legal:
                    raise CandidateStop("planned_joint_limit_violation")
                joint_order, position_units, velocity_units, force_units, drives = [], [], [], [], []
                for entity_index, entity in enumerate(entities):
                    for joint in entity.get_active_joints():
                        joint_order.append(f"entity{entity_index}:{joint.get_name()}")
                        prismatic = "prismatic" in str(joint.type).lower()
                        position_units.append("m" if prismatic else "rad")
                        velocity_units.append("m/s" if prismatic else "rad/s")
                        force_units.append("N" if prismatic else "N*m")
                        drives.append({"joint": joint_order[-1], "mode": joint.get_drive_mode(),
                                       "stiffness": float(joint.get_stiffness()), "damping": float(joint.get_damping()),
                                       "force_limit": float(joint.get_force_limit())})
                fields = {name: dict(joint_order=joint_order, units=units,
                                    mode="absolute_native_drive_target" if "drive" in name else "native_feedforward_force",
                                    chunk_shape=[15, len(joint_order)])
                          for name, units in (("joint_drive_position", position_units),
                                              ("joint_drive_velocity", velocity_units),
                                              ("feedforward_force", force_units))}
                fields["valid_substeps"] = dict(mode="valid_prefix_mask", units="bool", chunk_shape=[15],
                                                meaning="only true rows were applied; padded zeros were not executed")
                dt = float(scene.get_timestep())
                profile = dict(benchmark_id="robotwin", backend_id="sapien", robot_id=robot,
                               control_mode="native_dense_joint_position_velocity", command_fields=fields,
                               physics_frequency_hz=1 / dt, control_frequency_hz=1 / (15 * dt),
                               timing_mode="dense_physics_commands_in_observation_windows",
                               final_window="may have fewer than 15 physics commands; use valid_substeps and sim_time_ns",
                               joint_order=joint_order, coordinate_frame="native robot articulation joints",
                               native_drive_properties=drives,
                               image_transform="nearest resize to width<=128, preserve aspect ratio",
                               reward_available=False, reward_definition="zero placeholder; native task provides no reward",
                               state_actor_order=[f"{i}:{actor.get_name()}" for i, actor in enumerate(actors)],
                               state_pose_convention="native world xyz metres + quaternion wxyz",
                               end_condition="native expert returns, plan/joint-limit/native-success checks pass")
                profile.update(semantic_schema=SCHEMA, semantic_objects=dict(semantic.objects),
                               semantic_object_bindings=semantic.bindings,
                               gripper_cache_semantics="float64 [left,right] native commanded normalized cache; not measured opening",
                               predicate_endpoints={"initial": initial, "final": final})
                quality = dict(native_success=True, complete_episode=True, finite=True,
                               native_success_definition="plan_success AND check_success AND planned_joints_legal",
                               steps=buffer.steps, physics_steps=scene.physics_steps,
                               planned_joint_max_excess=float(excess), reward_available=False,
                               initial_state_success=False)
                provenance = dict(provider=PROVIDER, backend="SAPIEN", source=identity,
                                  sampling_preset=kind, seed_scope={"native": True, "python": True,
                                  "numpy": True, "torch": True},
                                  initialization="native setup_demo(seed), post-settle initial state in state__ fields",
                                  command_capture="native articulation drive target/velocity and qf before every scene.step",
                                  sapien_version=getattr(sapien, "__version__", "unknown"))
                return buffer.finish(), profile, quality, provenance
            finally:
                if env is not None and hasattr(env, "scene"):
                    env.close_env(clear_cache=True)
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        os.chdir(previous_cwd)
