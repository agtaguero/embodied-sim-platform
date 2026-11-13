"""Pinned ManiSkill 3.0.1 experts with real control-period recording."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np

from .native import CandidateStop, EpisodeBuffer, array, generation_loop, numeric_tree, scalar


SOLVERS = {
    "PickCube-v1": "pick_cube", "PushCube-v1": "push_cube",
    "StackCube-v1": "stack_cube", "PegInsertionSide-v1": "peg_insertion_side",
    "PlugCharger-v1": "plug_charger", "PlaceSphere-v1": "place_sphere",
    "PullCubeTool-v1": "pull_cube_tool", "LiftPegUpright-v1": "lift_peg_upright",
    "PullCube-v1": "pull_cube", "DrawTriangle-v1": "draw_triangle",
    "DrawSVG-v1": "draw_svg", "StackPyramid-v1": "stack_pyramid",
}


def drawing_planner_type(native_type):
    """Repair the pinned 3.0.1 stick constructor inside the generation worker.

    The native subclass forwards a gripper visualization parameter to the base
    arm planner, whose signature does not accept it. Keep all planning methods
    and limits unchanged; installed packages and evaluation remain untouched.
    """
    base_type = native_type.__bases__[0]

    class DrawingPlanner(native_type):
        def __init__(self, env, debug=False, vis=True, base_pose=None,
                     visualize_target_grasp_pose=True, print_env_info=True,
                     joint_vel_limits=.9, joint_acc_limits=.9):
            base_type.__init__(self, env, debug=debug, vis=vis, base_pose=base_pose,
                               print_env_info=print_env_info, joint_vel_limits=joint_vel_limits,
                               joint_acc_limits=joint_acc_limits)

    return DrawingPlanner


def native_state_arrays(state):
    """Keep large drawing scenes below the dataset's named-array limit.

    Drawing environments have hundreds of homogeneous ink actors. Pack all
    actor states into one matrix, preserving the lexicographic name order in
    the episode profile rather than dropping state or relaxing the contract.
    """
    actors = state.get("actors", {})
    if len(actors) <= 128:
        return numeric_tree(state, unbatch=True)
    packed = []
    for name in sorted(actors):
        value = array(actors[name])
        if value.shape != (1, 13):
            raise ValueError("Packed native actor state must have one 13-value world state")
        packed.append(value[0])
    fields = numeric_tree({key: value for key, value in state.items() if key != "actors"}, unbatch=True)
    fields["actors_packed"] = np.stack(packed)
    return fields


def observation_frame(env, obs):
    """Policy observations are RGB/proprioception; native hidden state is separate."""
    native = env.unwrapped
    frame = {}
    for camera, values in sorted(obs.get("sensor_data", {}).items()):
        if "rgb" not in values:
            continue
        image = array(values["rgb"])
        if image.ndim == 4 and image.shape[0] == 1:
            image = image[0]
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[-1] != 3:
            raise ValueError("ManiSkill RGB must be uint8 HWC")
        frame[f"obs__rgb_{camera}"] = image
    if not any(key.startswith("obs__rgb_") for key in frame):
        raise ValueError("native generation requires at least one RGB camera")
    frame.update({"obs__" + key: value for key, value in
                  numeric_tree(native.agent.get_proprioception(), unbatch=True).items()})
    frame.update({"state__" + key: value for key, value in
                  native_state_arrays(native.get_state_dict()).items()})
    return frame


class RecordingEnv:
    """A minimal Gym proxy passed to the official solver (not its unwrapped env)."""
    def __init__(self, env, buffer, seed, capture=observation_frame):
        self.env, self.buffer, self.seed, self.capture = env, buffer, seed, capture
        self.last_info = {}
        self.success = False

    def __getattr__(self, name):
        return getattr(self.env, name)

    @property
    def unwrapped(self):
        return self.env.unwrapped

    def reset(self, *, seed=None, **kwargs):
        if seed != self.seed:
            raise ValueError("solver changed the frozen candidate seed")
        if self.buffer.frames:
            raise ValueError("solver attempted a second reset in one candidate")
        self.buffer.check()
        obs, info = self.env.reset(seed=seed, **kwargs)
        if bool(scalar(info.get("success", False))):
            raise CandidateStop("initial_state_success")
        self.buffer.reset(self.capture(self.env, obs))
        self.last_info = info
        return obs, info

    def step(self, action):
        self.buffer.check()
        command = array(array(action).astype(np.float32))
        shape = tuple(self.env.unwrapped.single_action_space.shape)
        if command.shape != shape:
            raise ValueError(f"expert command shape {command.shape} differs from {shape}")
        space = self.env.unwrapped.single_action_space
        if np.any(command < np.asarray(space.low) - 1e-5) or np.any(command > np.asarray(space.high) + 1e-5):
            raise CandidateStop("command_out_of_bounds")
        obs, reward, terminated, truncated, info = self.env.step(command)
        self.last_info = info
        self.success = bool(scalar(info.get("success", False)))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        timestep = float(self.unwrapped.control_timestep)
        self.buffer.append({"command__environment_action": command}, self.capture(self.env, obs),
                           float(scalar(reward)), terminated or self.success,
                           truncated and not self.success,
                           round((self.buffer.steps + 1) * timestep * 1_000_000_000))
        if self.success:
            raise CandidateStop("native_success", success=True)
        if terminated or truncated:
            raise CandidateStop("native_terminated" if terminated else "native_horizon")
        if self.buffer.steps >= self.buffer.max_steps:
            raise CandidateStop("step_budget")
        return obs, reward, terminated, truncated, info


def _runtime_paths(execution):
    project = execution.get("project_root")
    if project is None:
        python = Path(execution["python"]).absolute()
        project = next((parent.parent for parent in python.parents if parent.name == ".runtimes"),
                       Path(__file__).resolve().parents[2])
    project = Path(project)
    return (Path(execution.get("asset_root", project / ".runtimes/assets/maniskill")),
            Path(execution.get("cache_root", project / ".cache")))


def generate(spec, output_dir, emit):
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    task_id = recipe["task_id"]
    if task_id not in SOLVERS:
        raise ValueError("no registered official ManiSkill expert for this task")
    if recipe.get("method") != "SCRIPT_PLANNER" or recipe.get("control_mode") != "pd_joint_pos":
        raise ValueError("ManiSkill experts require SCRIPT_PLANNER / pd_joint_pos")
    if importlib.metadata.version("mani-skill") != "3.0.1":
        raise RuntimeError("generation requires fixed ManiSkill 3.0.1")
    from .native_maniskill_assets import verify_assets
    package_assets = importlib.metadata.distribution("mani-skill").locate_file("mani_skill/assets")
    verify_assets(execution.get("panda_expert_assets"), package_assets, recipe["robot_id"])
    asset_root, cache_root = _runtime_paths(execution)
    os.environ["MS_ASSET_DIR"] = str(asset_root)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_root / "matplotlib"))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, missing_assets, _verify_native_task

    torch.set_num_threads(1)
    task = task_metadata(task_id)
    _verify_native_task(task, REGISTERED_ENVS[task_id])
    robot = recipe.get("robot_id") or task["default_robot"]
    if robot != task["default_robot"] or robot not in {"panda", "panda_wristcam", "panda_stick"}:
        raise ValueError("official solver is only registered for its native Panda embodiment")
    absent = missing_assets(task, asset_root, robot)
    if absent:
        raise RuntimeError("Missing generation assets: " + ", ".join(absent))
    solver_module = importlib.import_module("mani_skill.examples.motionplanning.panda.solutions." + SOLVERS[task_id])
    solve = solver_module.solve
    original_stick_planner = None
    if task_id in {"DrawTriangle-v1", "DrawSVG-v1"}:
        original_stick_planner = solver_module.PandaStickMotionPlanningSolver
        solver_module.PandaStickMotionPlanningSolver = drawing_planner_type(original_stick_planner)
    import mplib.pymp as pymp
    planner_seed = getattr(pymp, "set_global_seed", None)
    # No on-demand installs/downloads inside a frozen generation run.
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError(f"Missing installed ManiSkill generation asset: {message}")
    download_asset.prompt_yes_no = reject_download

    def run_candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(request["max_steps"], remaining_bytes, deadline)
        try:
            if planner_seed is not None:
                planner_seed(seed)
            kwargs = dict(num_envs=1, obs_mode="rgb", control_mode="pd_joint_pos",
                          reward_mode=task["default_reward_mode"], sim_backend="physx_cpu",
                          render_backend="gpu", render_mode=None,
                          sensor_configs={"width": 128, "height": 128, "shader_pack": "minimal"},
                          max_episode_steps=int(request["max_steps"]))
            if not task.get("fixed_robot"):
                kwargs["robot_uids"] = robot
            env = gym.make(task_id, **kwargs)
            recording = RecordingEnv(env, buffer, seed)
            try:
                result = solve(recording, seed=seed, debug=False, vis=False)
            except CandidateStop as exc:
                if not exc.success:
                    raise
            else:
                if isinstance(result, (int, np.integer)) and result == -1:
                    raise CandidateStop("motion_plan_failed")
                if not recording.success:
                    raise CandidateStop("native_task_failure")
            native = env.unwrapped
            joint_names = list(native.agent.arm_joint_names)
            observed_joints = list(native.agent.robot.get_active_joints())
            observed_order = [joint.name for joint in observed_joints]
            observed_units = ["m" if "prismatic" in str(joint.type) else "rad" for joint in observed_joints]
            has_gripper = robot != "panda_stick"
            command_order = joint_names + (["gripper_mimic_normalized"] if has_gripper else [])
            profile = dict(benchmark_id="maniskill", backend_id="sapien", robot_id=robot,
                           control_mode="pd_joint_pos", control_frequency_hz=float(native.control_freq),
                           physics_frequency_hz=float(native.sim_freq), observation_mode="rgb+proprioception",
                           camera_resolution=[128, 128],
                           observation_fields={
                               "rgb_*": {"layout": "HWC", "channels": "RGB", "dtype": "uint8", "range": [0, 255]},
                               "qpos": {"joint_order": observed_order, "units": observed_units,
                                        "frame": "native articulation joint coordinates"},
                               "qvel": {"joint_order": observed_order,
                                        "units": [unit + "/s" for unit in observed_units]}},
                           command_fields={"environment_action": {
                               "joint_order": command_order, "mode": "absolute_joint_position",
                               "units": ["rad"] * len(joint_names) + (["normalized_-1_1"] if has_gripper else []),
                               "gripper_mapping": "Panda mimic controller: [-1,1] -> [-0.01,0.04] m" if has_gripper else None,
                               "applied_at": "one native env.step per transition"}},
                           state_fields_scope="privileged native get_state_dict, excluded from policy observations",
                           state_fields_layout={
                               "actors_*": "world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)",
                               "articulations_*": "world root xyz(m), quaternion(wxyz), root linear velocity(m/s), root angular velocity(rad/s), qpos, qvel; robot joint order/units match observation_fields",
                               "static_actors": "native get_state_dict omits static actors; native reset(seed) reconstructs them"},
                           end_condition="first native success; complete terminal frame retained")
            if "state__actors_packed" in buffer.frames[0]:
                profile["state_actor_order"] = sorted(native.get_state_dict()["actors"])
                profile["state_fields_layout"]["actors_packed"] = (
                    "rows follow state_actor_order; each is world xyz(m), quaternion(wxyz), "
                    "linear velocity(m/s), angular velocity(rad/s)")
            quality = dict(native_success=True, native_success_definition="ManiSkill evaluate/info.success",
                           steps=buffer.steps, complete_episode=True, finite=True, reward_available=True,
                           initial_state_success=False)
            provenance = dict(backend="SAPIEN", runtime_version="3.0.1", provider="maniskill_motionplanning",
                              solver_module=solve.__module__, seed_scope={"environment": True, "python": True,
                              "numpy": True, "torch": True, "mplib_global": planner_seed is not None},
                              initialization="native reset(seed), initial full state recorded in state__ fields")
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, run_candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
        if original_stick_planner is not None:
            solver_module.PandaStickMotionPlanningSolver = original_stick_planner
