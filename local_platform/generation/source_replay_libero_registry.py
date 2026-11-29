"""Current-native source replay for remaining registered LIBERO tasks using software EGL.

This provider shares current-state sampling/model helpers with the earlier
LIBERO providers and freezes its own source registry and software rendering
binding. Changes to those shared execution helpers require fresh acceptance.
"""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import hashlib
import json
from pathlib import Path

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop
from .source_replay import selected_episode
from .libero_registry_sources import verify_source
from .libero_model_names import bind_recorded_model_names
from .libero_software_renderer import configure as configure_renderer, inspect_current as inspect_renderer
from .libero_shared.replay import observation_frame, relocate_model_assets, step_current_frame


def generate(spec, output_dir, emit):
    device = configure_renderer(spec["execution"]["software_rendering"])
    source = verify_source(spec)
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    from local_platform.runners.libero import source_identity, _configure_source, resolve_task, native_task, task_files
    from .identity import verified_release
    identity = execution["libero_source_identity"] if verified_release(spec) else source_identity(execution["source_path"])
    if identity != execution.get("libero_source_identity"):
        raise ValueError("Native LIBERO source/assets differ from the frozen plan")
    config = _configure_source(Path(output_dir), identity["source_path"])
    import h5py
    import torch
    import robosuite
    import libero.libero as native_libero
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import OffScreenRenderEnv
    if Path(native_libero.config_file).resolve() != config:
        raise ValueError("LIBERO must import with the isolated replay configuration")
    torch.set_num_threads(assigned_cpu_threads())
    device["cuda_device_count"] = torch.cuda.device_count()
    if device["cuda_device_count"] != 0:
        raise ValueError("LIBERO software rendering must not expose CUDA devices")
    task = resolve_task(recipe["task_id"])
    suite, task_index, _ = native_task(benchmark, task)
    bddl, _ = task_files(identity, suite, task_index, task)

    def run_candidate(index, seed, deadline, remaining_bytes):
        episode = selected_episode(spec, index)
        buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
        env = None
        try:
            with h5py.File(Path(source["directory"]) / "trajectory.h5", "r") as data:
                native_args = json.loads(data["data"].attrs["env_args"])
                group = data["data"][episode["key"]]
                actions = np.asarray(group["actions"])
                initial = np.asarray(group["states"][0], dtype=np.float64)
                model = group.attrs["model_file"]
                if isinstance(model, bytes):
                    model = model.decode()
            # Never pass arbitrary dataset env kwargs to a constructor. Bind the
            # exact task and native controller below; reject incompatible metadata.
            kwargs = native_args["env_kwargs"]
            controller = kwargs.get("controller_configs", {})
            if (controller.get("type") != "OSC_POSE" or kwargs.get("robots") not in ("Panda", ["Panda"]) or
                    kwargs.get("control_freq") != 20):
                raise ValueError("Official LIBERO source controller/robot/frequency differs")
            env = OffScreenRenderEnv(bddl_file_name=str(bddl), robots=["Panda"], controller="OSC_POSE",
                                     control_freq=20, initialization_noise=None, ignore_done=True,
                                     horizon=request["max_steps"] + 1, camera_names=["agentview", "robot0_eye_in_hand"],
                                     camera_heights=128, camera_widths=128)
            # Controller defaults must match source collection semantics exactly.
            current_controller = robosuite.load_controller_config(default_controller="OSC_POSE")
            for key, value in current_controller.items():
                if key in controller and controller[key] != value:
                    raise ValueError("Source controller configuration differs: " + key)
            env.seed(seed)
            env.reset()
            original_model_sha256 = hashlib.sha256(model.encode()).hexdigest()
            model = relocate_model_assets(model, Path(identity["source_path"]) / "libero/libero/assets",
                                          Path(robosuite.__file__).parent / "models/assets")
            model, name_binding = bind_recorded_model_names(model, recipe["task_id"])
            env.reset_from_xml_string(model)
            env.sim.reset()
            obs = env.regenerate_obs_from_state(initial)
            renderer = inspect_renderer(env, device)
            if bool(env.check_success()):
                raise CandidateStop("initial_state_success")
            buffer.reset(observation_frame(env, obs))
            initial_time, success = float(env.sim.data.time), False
            for raw in actions:
                buffer.check()
                command = array(raw)
                obs, reward, success, truncated = step_current_frame(env, command)
                buffer.append({"command__environment_action": command}, observation_frame(env, obs), float(reward),
                              success, truncated,
                              round((float(env.sim.data.time) - initial_time) * 1e9))
                if success:
                    break
                if truncated:
                    raise CandidateStop("native_horizon")
            if not success:
                raise CandidateStop("source_actions_exhausted_without_native_success")
            profile = {"benchmark_id": "libero", "backend_id": "mujoco", "robot_id": "Panda",
                       "control_mode": "OSC_POSE", "control_frequency_hz": 20, "rendering": renderer,
                       "observation_mode": "rgb+proprioception", "camera_resolution": [128, 128],
                       "observation_fields": {"rgb_*": {"layout": "HWC", "origin": "top-left", "channels": "RGB"},
                                              "eef_quat": {"order": "xyzw"}, "joint_pos": {"units": "rad"}},
                       "command_fields": {"environment_action": {"order": ["dx", "dy", "dz", "dax", "day", "daz", "gripper"],
                           "units": ["normalized_requested"] * 7, "mode": "delta OSC pose and gripper; exact source command submitted",
                           "controller_config": current_controller, "native_processing": "robosuite controller clips and scales normalized requested input; gripper uses native controller semantics"}},
                       "state_fields_scope": "privileged flattened MuJoCo state, excluded from policy observations",
                       "state_synchronization": "native forward after each control step; forced current camera and proprio sampling; no extra physics step",
                       "reward_definition": "native reward(command) recomputed on the refreshed current state",
                       "end_condition": "first current-state native BDDL success after forward; horizon uses native env.done; complete terminal frame retained"}
            quality = {"native_success": True, "native_success_definition": "LIBERO env.check_success() / BDDL predicate on refreshed current state after native forward",
                       "steps": buffer.steps, "complete_episode": True, "finite": True,
                       "reward_available": True, "initial_state_success": False}
            provenance = {"provider": "libero_registry_source_replay", "rendering": renderer, "source_id": source["source"]["id"],
                          "source_sha256": source["source"]["sha256"], "source_episode": episode["key"],
                          "source_steps": len(actions), "model_xml_sha256": hashlib.sha256(model.encode()).hexdigest(),
                          "source_model_xml_sha256": original_model_sha256,
                          "initialization": source["source"]["reset_policy"], "generation_method": "SOURCE_REPLAY",
                          "scene_augmentation": False, "state_forcing_after_initialization": False,
                          "bddl_sha256": task["bddl_sha256"]}
            if name_binding is not None:
                provenance["model_name_binding"] = name_binding
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
