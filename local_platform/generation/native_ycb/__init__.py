"""Local geometry planner for the unchanged native PickSingleYCB task."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..native_maniskill import RecordingEnv, _runtime_paths, observation_frame
from .assets import verify_assets

TASK = 'PickSingleYCB-v1'
PROVIDER = 'maniskill_ycb_geometry'
JOINTS = [f'panda_joint{i}' for i in range(1, 8)]


def translated_tcp(tcp, object_position, goal):
    """Translate the measured held object to its goal without rotating the grasp."""
    tcp, obj, goal = (np.asarray(value, dtype=float) for value in (tcp, object_position, goal))
    if tcp.shape != (7,) or obj.shape != (3,) or goal.shape != (3,) or not all(np.isfinite(v).all() for v in (tcp, obj, goal)):
        raise ValueError('Invalid measured YCB grasp/goal state')
    return np.r_[tcp[:3] + goal - obj, tcp[3:]]


def validate_controller(native, assets):
    if native.agent.uid != 'panda_wristcam' or Path(native.agent.urdf_path).resolve() != Path(assets['urdf']):
        raise ValueError('YCB expert requires the frozen wrist-camera Panda')
    controllers = native.agent.controller.controllers
    arm, gripper = controllers['arm'].config, controllers['gripper'].config
    if (list(arm.joint_names) != JOINTS or arm.normalize_action or arm.use_delta or arm.use_target or arm.interpolate
            or arm.lower is not None or arm.upper is not None or arm.drive_mode != 'force'):
        raise ValueError('YCB arm controller must use absolute native joint targets')
    if (not gripper.normalize_action or gripper.use_delta or gripper.use_target or gripper.interpolate
            or gripper.lower != -.01 or gripper.upper != .04):
        raise ValueError('YCB gripper controller mapping changed')
    for config in (arm, gripper):
        for name, expected in [('stiffness', 1000), ('damping', 100), ('force_limit', 100)]:
            if not np.all(np.asarray(getattr(config, name)) == expected):
                raise ValueError('YCB native PD gain changed: ' + name)
    space = native.single_action_space
    limits = array(native.agent.robot.get_qlimits())[0, :7]
    if (space.shape != (8,) or not np.allclose(space.low[:7], limits[:, 0])
            or not np.allclose(space.high[:7], limits[:, 1]) or space.low[-1] != -1 or space.high[-1] != 1):
        raise ValueError('YCB native action order/bounds changed')
    if native.goal_thresh != .025:
        raise ValueError('YCB native success threshold changed')


def capture(env, obs):
    native = env.unwrapped
    return {**observation_frame(env, obs),
            'state__object_pose_world_wxyz': array(native.obj.pose.raw_pose)[0],
            'state__goal_pose_world_wxyz': array(native.goal_site.pose.raw_pose)[0],
            'state__tcp_pose_world_wxyz': array(native.agent.tcp.pose.raw_pose)[0]}


def solve(recording, seed, assets):
    import sapien
    from mani_skill.examples.motionplanning.panda.motionplanner import PandaArmMotionPlanningSolver
    from mani_skill.examples.motionplanning.base_motionplanner.utils import get_actor_obb, compute_grasp_info_by_obb
    recording.reset(seed=seed)
    native = recording.unwrapped
    validate_controller(native, assets)
    obb = get_actor_obb(native.obj)
    info = compute_grasp_info_by_obb(obb, approaching=[0, 0, -1],
        target_closing=array(native.agent.tcp.pose.to_transformation_matrix())[0, :3, 1], depth=.025)
    if not np.isfinite(info['extents']).all() or info['extents'][1] > .075:
        raise CandidateStop('object_exceeds_top_down_grasp_width')
    grasp = native.agent.build_grasp_pose([0, 0, -1], info['closing'], info['center'])
    planner = PandaArmMotionPlanningSolver(recording, debug=False, vis=False, base_pose=native.agent.robot.pose,
        visualize_target_grasp_pose=False, print_env_info=False)
    def move(pose):
        result = planner.move_to_pose_with_screw(pose)
        if isinstance(result, (int, np.integer)) and result == -1:
            raise CandidateStop('motion_plan_failed')
    try:
        move(grasp * sapien.Pose([0, 0, -.10]))
        move(grasp)
        planner.close_gripper(t=12)
        if not bool(array(native.agent.is_grasping(native.obj)).item()):
            raise CandidateStop('native_grasp_failed')
        tcp = array(native.agent.tcp.pose.raw_pose)[0]
        lift = tcp.copy(); lift[2] += .10
        move(sapien.Pose(lift[:3], lift[3:]))
        if not bool(array(native.agent.is_grasping(native.obj)).item()):
            raise CandidateStop('native_grasp_lost_after_lift')
        target = translated_tcp(array(native.agent.tcp.pose.raw_pose)[0],
            array(native.obj.pose.p)[0], array(native.goal_site.pose.p)[0])
        move(sapien.Pose(target[:3], target[3:]))
        planner.close_gripper(t=20)
    finally:
        planner.close()


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if (recipe['task_id'] != TASK or recipe['provider'] != PROVIDER or recipe['robot_id'] != 'panda_wristcam'
            or recipe['method'] != 'SCRIPT_PLANNER' or recipe['control_mode'] != 'pd_joint_pos'):
        raise ValueError('Unregistered native YCB geometry planner binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('YCB expert requires pinned ManiSkill 3.0.1')
    assets = verify_assets(execution['ycb_native_assets'])
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    if str(installed) != assets['package_root']:
        raise ValueError('YCB assets do not belong to the installed native source')
    asset_root, cache_root = _runtime_paths(execution)
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    import mplib.pymp as pymp
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task
    task = task_metadata(TASK)
    _verify_native_task(task, REGISTERED_ENVS[TASK])
    torch.set_num_threads(1)
    planner_seed = getattr(pymp, 'set_global_seed', None)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed YCB generation asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download
    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        try:
            if planner_seed is not None:
                planner_seed(seed)
            env = gym.make(TASK, num_envs=1, robot_uids='panda_wristcam', obs_mode='rgb', control_mode='pd_joint_pos',
                reward_mode=task['default_reward_mode'], sim_backend='physx_cpu', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=request['max_steps'])
            recording = RecordingEnv(env, buffer, seed, capture=capture)
            try:
                solve(recording, seed, assets)
            except CandidateStop as exc:
                if not exc.success:
                    raise
            if not recording.success:
                raise CandidateStop('native_task_failure')
            native = env.unwrapped
            profile = {'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'robot_id': 'panda_wristcam',
                'control_mode': 'pd_joint_pos', 'control_frequency_hz': float(native.control_freq),
                'physics_frequency_hz': float(native.sim_freq), 'camera_resolution': [128, 128],
                'command_fields': {'environment_action': {'order': JOINTS + ['gripper_mimic'],
                    'units': ['rad'] * 7 + ['normalized'], 'mode': 'absolute native arm joint targets and gripper [-1,1] -> [-0.01,0.04] m'}},
                'state_pose_convention': 'native world xyz m + quaternion wxyz',
                'end_condition': 'first native success: object-to-goal distance <=0.025 m AND max arm velocity <=0.2 rad/s'}
            quality = {'native_success': True, 'complete_episode': True, 'finite': True, 'initial_state_success': False,
                'steps': buffer.steps, 'reward_available': True, 'native_success_definition': 'unchanged native PickSingleYCB-v1 evaluate/info.success'}
            provenance = {'provider': PROVIDER, 'backend': 'SAPIEN', 'runtime_version': '3.0.1',
                'expert_origin': 'local geometry script using pinned official Panda motion-planning primitives',
                'official_task_expert': False, 'selected_object': native._objs[0].name,
                'initialization': 'one native reset(seed); original object sampling and goal sampling; no post-reset state writes',
                'scene_asset_identity': assets, 'seed_scope': {'environment': True, 'python': True, 'numpy': True, 'torch': True, 'mplib_global': planner_seed is not None}}
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                # Keep the original native sample for rejected candidates too;
                # accepted episodes alone would hide width/planning selection.
                objects = getattr(env.unwrapped, '_objs', ())
                if objects:
                    emit('native_object_selection', candidate_id=f'candidate-{index:06d}',
                         candidate_index=index, seed=seed, object_name=objects[0].name)
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
