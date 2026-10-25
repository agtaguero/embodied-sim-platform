"""Pinned LIBERO human-demo action replay with fresh native observations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop
from .source_replay import selected_episode, verify_source
from .libero_software_renderer import configure as configure_renderer, inspect_current as inspect_renderer


def step_current_frame(env, command):
    """Execute once, then sample the resulting physical state consistently.

    Pinned robosuite finishes mj_step with derived poses/contact caches from
    before its final integration. Its returned observations, reward and LIBERO
    done (which is overwritten with success) can therefore refer to an older
    state. Forward does not integrate or issue another controller command, but
    it does refresh solver caches. Forced sampling advances observable clocks;
    both effects are part of the new execution identity and can affect later
    frames, so trajectories must be validated again under this implementation.
    """
    env.step(command)
    current_time = float(env.sim.data.time)
    env.sim.forward()
    env._post_process()
    obs = env.env._get_observations(force_update=True)
    success = bool(env.check_success())
    reward = float(env.env.reward(command))
    # The wrapper's returned done is stale task success, not the horizon flag.
    truncated = bool(env.env.done) and not success
    if float(env.sim.data.time) != current_time:
        raise ValueError("LIBERO observation refresh advanced simulation time")
    return obs, reward, success, truncated


def observation_frame(env, obs):
    frame = {}
    for camera in ("agentview", "robot0_eye_in_hand"):
        image = array(obs[camera + "_image"])
        if image.dtype != np.uint8 or image.shape != (128, 128, 3):
            raise ValueError("LIBERO replay requires native uint8 128x128 RGB")
        frame["obs__rgb_" + camera] = np.ascontiguousarray(image[::-1])
    for field in ("joint_pos", "joint_vel", "eef_pos", "eef_quat", "gripper_qpos", "gripper_qvel"):
        if "robot0_" + field in obs:
            frame["obs__" + field] = array(obs["robot0_" + field])
    frame["state__mujoco_flattened"] = array(env.get_sim_state())
    return frame


def check_model_files(xml, roots):
    """Only the pinned native asset trees may resolve source model file references."""
    tree = ET.fromstring(xml)
    roots = [Path(root).resolve() for root in roots]
    for node in tree.iter():
        for attribute in ("file", "meshdir", "texturedir", "assetdir"):
            value = node.get(attribute)
            if value and not any(Path(value).resolve().is_relative_to(root) for root in roots):
                raise ValueError("Source model references an asset outside the pinned runtime")
    return xml


def relocate_model_assets(xml, libero_assets, robosuite_assets):
    """Relocate only known upstream asset suffixes, retaining model physics."""
    tree = ET.fromstring(xml)
    for node in tree.iter():
        value = node.get("file")
        if not value:
            continue
        parts = Path(value).parts
        selected = None
        for index in range(len(parts) - 1):
            if parts[index:index + 2] in (("libero", "assets"), ("chiliocosm", "assets")):
                selected = (Path(libero_assets), parts[index + 2:])
            elif parts[index:index + 3] == ("robosuite", "models", "assets"):
                selected = (Path(robosuite_assets), parts[index + 3:])
        if selected:
            root, suffix = selected
            candidate = root.joinpath(*suffix).resolve()
            if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
                raise ValueError("Source model asset is missing or escapes the pinned tree")
            node.set("file", str(candidate))
    # All model file references above are absolute pinned assets. Legacy models
    # retain meshdir="meshes/", which is then unused; keep search directories
    # inside the same pinned tree rather than resolving against the worker cwd.
    compiler = tree.find("compiler")
    if compiler is not None:
        for attribute in ("meshdir", "texturedir", "assetdir"):
            if compiler.get(attribute):
                compiler.set(attribute, str(Path(libero_assets).resolve()))
    return check_model_files(ET.tostring(tree, encoding="unicode"), [libero_assets, robosuite_assets])


def generate(spec, output_dir, emit):
    device = configure_renderer(spec["execution"]["software_rendering"])
    source = verify_source(spec)
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    from local_platform.runners.libero import source_identity, _configure_source, resolve_task, native_task, task_files
    identity = source_identity(execution["source_path"])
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
    torch.set_num_threads(1)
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
            provenance = {"provider": "libero_source_replay", "rendering": renderer, "source_id": source["source"]["id"],
                          "source_sha256": source["source"]["sha256"], "source_episode": episode["key"],
                          "source_steps": len(actions), "model_xml_sha256": hashlib.sha256(model.encode()).hexdigest(),
                          "source_model_xml_sha256": original_model_sha256,
                          "initialization": source["source"]["reset_policy"], "generation_method": "SOURCE_REPLAY",
                          "scene_augmentation": False, "state_forcing_after_initialization": False,
                          "bddl_sha256": task["bddl_sha256"]}
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
