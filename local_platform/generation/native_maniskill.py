"""Pinned ManiSkill 3.0.1 experts with real control-period recording."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import importlib
import importlib.metadata
import os

import numpy as np

from .native import CandidateStop, EpisodeBuffer, generation_loop
from .maniskill_shared.common import RecordingEnv, _runtime_paths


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

    torch.set_num_threads(assigned_cpu_threads())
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
