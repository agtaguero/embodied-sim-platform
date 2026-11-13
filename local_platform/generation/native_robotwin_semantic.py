"""Two randomized experts with explicit task-owned actor and gripper-cache state.

The native expert/physics/control recorder is unchanged.  A small private copy
of generate keeps this recording contract isolated from existing providers.
"""
from __future__ import annotations

from functools import wraps
import importlib
import os
from pathlib import Path
import time

import numpy as np

from .native import CandidateStop, EpisodeBuffer, generation_loop
from .native_robotwin import (RecordingScene, _activate, _setup_demo, _unstable_error_type, drive_command,
                              observation_frame, robot_entities)

PROVIDER = "robotwin_semantic_roles_expert"
SCHEMA = "robotwin-semantic-roles.v1"
TASK_ROLES = {"move_playingcard_away": ("playingcards",),
              "place_container_plate": ("container", "plate")}


def validate_recipe(recipe):
    task = recipe.get("task_id")
    expected = {"id": f"robotwin.{task}.randomized.script.v1", "task_id": task,
                "benchmark_id": "robotwin", "provider": PROVIDER, "release": "1.1.0",
                "backend_id": "sapien", "robot_id": "aloha-agilex", "method": "SCRIPT_PLANNER",
                "control_mode": "native_dense_joint_position_velocity",
                "robotwin_task_config": "randomized", "sampling_preset": "randomized"}
    if task not in TASK_ROLES or any(recipe.get(k) != v for k, v in expected.items()):
        raise ValueError("Unregistered semantic-role recipe/robot/controller binding")
    return task


def _model_id(value, allowed):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or int(value) not in allowed:
        raise ValueError("Invalid native semantic model identity")
    return int(value)


def _guarded(method):
    """An expert catching a recording error cannot later resurrect a candidate."""
    @wraps(method)
    def run(self, *args, **kwargs):
        if self.failure is not None:
            raise self.failure
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:
            self.failure = exc
            raise
    return run


class SemanticState:
    """Bind native object handles, never names or assumed creation order."""
    def __init__(self, env, task, entities, actors):
        if task not in TASK_ROLES:
            raise ValueError("Unregistered semantic task")
        self.failure = None
        self.env, self.task, self.entities, self.actors = env, task, entities, tuple(actors)
        if not self.actors or len({id(a) for a in self.actors}) != len(self.actors):
            raise ValueError("Native actor handles must be unique")
        self.names = tuple(a.get_name() for a in self.actors)
        self.wrappers = {role: getattr(env, role) for role in TASK_ROLES[task]}
        self.objects = {}
        for role, wrapper in self.wrappers.items():
            matches = [i for i, actor in enumerate(self.actors) if actor is wrapper.actor]
            if len(matches) != 1:
                raise ValueError("Semantic role must match exactly one native actor handle")
            self.objects[role] = matches[0]
        if len(set(self.objects.values())) != len(self.objects):
            raise ValueError("Semantic roles must refer to distinct actors")
        self.bindings = self._bindings()
        self.verify()

    def _bindings(self):
        if self.task == "move_playingcard_away":
            models = {"playingcards": ("081_playingcards", _model_id(self.env.playingcards_id, {0, 1, 2}))}
        else:
            model = self.env.actor_name
            allowed = {"002_bowl": {1, 2, 3, 5}, "021_cup": {1, 2, 3, 4, 5, 6, 7}}
            if model not in allowed:
                raise ValueError("Invalid container model identity")
            models = {"container": (str(model), _model_id(self.env.container_id, allowed[model])),
                      "plate": ("003_plate", _model_id(self.env.plate_id, {0}))}
        bindings = {}
        for role, (name, model_id) in models.items():
            if self.actors[self.objects[role]].get_name() != name:
                raise ValueError("Native task object name differs from its declared model")
            bindings[role] = {"attribute": role + ".actor", "actor_name": name, "model_id": model_id}
        return bindings

    @_guarded
    def verify(self):
        current = tuple(self.env.scene.get_all_actors())
        if (len(current) != len(self.actors) or len({id(a) for a in current}) != len(current)
                or {id(a) for a in current} != {id(a) for a in self.actors}
                or tuple(a.get_name() for a in self.actors) != self.names):
            raise ValueError("Native actor membership or names changed during recording")
        for role, index in self.objects.items():
            wrapper = getattr(self.env, role)
            if wrapper is not self.wrappers[role] or wrapper.actor is not self.actors[index]:
                raise ValueError("Native semantic role changed during recording")
        if self._bindings() != self.bindings:
            raise ValueError("Native semantic model identity changed during recording")

    @_guarded
    def cache(self):
        values = []
        for side in ("left", "right"):
            value = np.asarray(getattr(self.env.robot, side + "_gripper_val"))
            if (value.shape != () or value.dtype.kind != "f" or value.dtype.itemsize not in (4, 8)
                    or not np.isfinite(value).all() or not 0 <= float(value) <= 1):
                raise ValueError("Native gripper command cache must be a finite floating scalar in [0,1]")
            converted = float(value)
            # float64 preserves float32/64 values exactly. Reject a native
            # scalar-promotion discrepancy at the strict threshold, not round it.
            if bool(getattr(self.env.robot, "is_" + side + "_gripper_open")()) != (converted > .8):
                raise ValueError("Native gripper-cache comparison precision differs")
            values.append(converted)
        return np.asarray(values, dtype=np.float64)

    @_guarded
    def capture(self):
        self.verify()
        frame = observation_frame(self.env, self.entities, self.actors)
        self.verify()
        frame["state__gripper_command_cache"] = self.cache()
        return frame

    @_guarded
    def endpoint(self, frame, frame_index, sim_time_ns):
        self.verify()
        cache = self.cache()
        recorded = frame["state__gripper_command_cache"]
        if recorded.dtype != np.float64 or recorded.shape != (2,) or not np.array_equal(cache, recorded):
            raise ValueError("Native endpoint cache differs from the saved physical frame")
        poses = frame["state__actor_pose_wxyz"]
        if poses.dtype != np.float32 or poses.shape != (len(self.actors), 7) or not np.isfinite(poses).all():
            raise ValueError("Invalid saved native actor pose shape/precision")
        objects = {}
        for role, index in self.objects.items():
            pose = self.wrappers[role].get_pose()
            raw = np.asarray([*pose.p, *pose.q])
            if raw.dtype != np.float32 or raw.shape != (7,) or not np.array_equal(raw, poses[index]):
                raise ValueError("Native endpoint role pose differs from its saved physical frame")
            objects[role] = raw.tolist()
        success = bool(self.env.check_success())
        self.verify()
        if not np.array_equal(cache, self.cache()):
            raise ValueError("Native predicate changed the gripper cache")
        return {"frame_index": int(frame_index), "sim_time_ns": int(sim_time_ns),
                "native_success": success, "gripper_command_cache": cache.tolist(),
                "object_pose_wxyz": objects}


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
    runtime_root = Path(execution.get("runtime_root", Path(__file__).resolve().parents[2]))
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
