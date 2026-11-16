"""Official ManiSkill xArm6/Robotiq planners with raw-angle command recording."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..maniskill_shared.common import RecordingEnv, _runtime_paths
from .assets import ARM_JOINTS, COMMAND_JOINTS, FINGER_JOINTS, PASSIVE_JOINTS, SOLVERS, verify_assets

PROVIDER = 'maniskill_xarm6_motionplanning'
ROBOT = 'xarm6_robotiq'
MIMIC = {'left_outer_knuckle_joint': {'joint': 'right_outer_knuckle_joint', 'multiplier': 1.0, 'offset': 0.0}}


def validate_controller(native, assets):
    agent = native.agent
    joints = list(agent.robot.get_active_joints())
    if (agent.uid != ROBOT or native.control_mode != 'pd_joint_pos'
            or list(agent.arm_joint_names) != ARM_JOINTS
            or [j.name for j in joints[:6]] != ARM_JOINTS
            or len(joints) != 12 or {j.name for j in joints} != set(assets['joint_limits_rad'])
            or any('revolute' not in str(j.type) for j in joints)):
        raise ValueError('xArm6 native joint/controller binding differs')
    if Path(agent.urdf_path).resolve() != Path(assets['urdf_path']).resolve():
        raise ValueError('xArm6 native URDF differs from frozen external assets')
    controller = agent.controller
    if (list(controller.controllers) != ['arm', 'gripper_active', 'gripper_passive']
            or dict(controller.action_mapping) != {'arm': (0, 6), 'gripper_active': (6, 7), 'gripper_passive': (7, 7)}):
        raise ValueError('xArm6 combined action layout differs')
    for key, names, drive in [('arm', ARM_JOINTS, (1e4, 1e3, 100, .1)),
                               ('gripper_active', FINGER_JOINTS, (1e5, 2000, .1, 1))]:
        config = controller.controllers[key].config
        if (list(config.joint_names) != names or config.normalize_action or config.use_delta or config.use_target
                or config.interpolate or config.drive_mode != 'force' or config.lower is not None or config.upper is not None):
            raise ValueError('xArm6 requires unnormalized absolute arm and gripper angles')
        for name, expected in zip(('stiffness', 'damping', 'force_limit', 'friction'), drive):
            if not np.all(np.broadcast_to(getattr(config, name), (len(names),)) == expected):
                raise ValueError('xArm6 native drive configuration differs: ' + name)
    gripper = controller.controllers['gripper_active']
    if (gripper.config.mimic != MIMIC or array(gripper.control_joint_indices).tolist() != [1]
            or tuple(gripper.single_action_space.shape) != (1,)):
        raise ValueError('xArm6 raw right-knuckle mimic binding differs')
    passive = controller.controllers['gripper_passive']
    if (list(passive.config.joint_names) != PASSIVE_JOINTS or tuple(passive.single_action_space.shape) != (0,)
            or np.any(np.asarray(passive.config.damping) != 0) or np.any(np.asarray(passive.config.friction) != 0)):
        raise ValueError('xArm6 passive finger configuration differs')
    limits = np.asarray([assets['joint_limits_rad'][name] for name in COMMAND_JOINTS])
    space = native.single_action_space
    if (tuple(space.shape) != (7,) or not np.allclose(space.low, limits[:, 0], rtol=0, atol=1e-6)
            or not np.allclose(space.high, limits[:, 1], rtol=0, atol=1e-6)):
        raise ValueError('xArm6 raw-angle action bounds differ from URDF limits')


def profile(native):
    observed = [joint.name for joint in native.agent.robot.get_active_joints()]
    return dict(benchmark_id='maniskill', backend_id='sapien', robot_id=ROBOT,
        control_mode='pd_joint_pos', control_frequency_hz=float(native.control_freq),
        physics_frequency_hz=float(native.sim_freq), observation_mode='rgb+proprioception', camera_resolution=[128, 128],
        observation_fields={'rgb_*': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255]},
            'qpos': {'joint_order': observed, 'units': ['rad'] * len(observed), 'frame': 'native articulation joint coordinates'},
            'qvel': {'joint_order': observed, 'units': ['rad/s'] * len(observed)}},
        command_fields={'environment_action': {'joint_order': COMMAND_JOINTS, 'mode': 'absolute_joint_position',
            'units': ['rad'] * 7, 'normalize_action': False,
            'gripper_mapping': 'right_outer_knuckle_joint raw radians; left_outer_knuckle_joint mimics 1:1; official open=0, closed=0.81 rad',
            'mimic': MIMIC, 'passive_joints': PASSIVE_JOINTS,
            'applied_at': 'one native env.step per transition'}},
        state_fields_scope='privileged native get_state_dict, excluded from policy observations',
        state_fields_layout={'actors_*': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_*': 'world root xyz(m), quaternion(wxyz), root linear velocity(m/s), root angular velocity(rad/s), qpos(rad), qvel(rad/s); joint order matches observation_fields',
            'static_actors': 'native reset(seed) reconstructs fixed table and ground'},
        end_condition='first native success; complete terminal frame retained')


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    task_id = recipe['task_id']
    if (task_id not in SOLVERS or recipe['provider'] != PROVIDER or recipe['robot_id'] != ROBOT
            or recipe['method'] != 'SCRIPT_PLANNER' or recipe['control_mode'] != 'pd_joint_pos'
            or recipe['backend_id'] != 'sapien'):
        raise ValueError('Unregistered xArm6 task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('xArm6 expert requires pinned ManiSkill 3.0.1')
    assets = verify_assets(execution['xarm6_native_assets'])
    installed_root = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if installed_root != Path(assets['package_root']) or asset_root.resolve() != Path(assets['asset_root']):
        raise ValueError('xArm6 asset/source root differs from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    import mplib.pymp as pymp
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task
    task = task_metadata(task_id)
    _verify_native_task(task, REGISTERED_ENVS[task_id])
    torch.set_num_threads(assigned_cpu_threads())
    solver_module = importlib.import_module('mani_skill.examples.motionplanning.xarm6.solutions.' + SOLVERS[task_id])
    if Path(solver_module.__file__).resolve() != installed_root / 'examples/motionplanning/xarm6/solutions' / (SOLVERS[task_id] + '.py'):
        raise ValueError('xArm6 official solver imported from a different source')
    solve = solver_module.solve
    planner_seed = getattr(pymp, 'set_global_seed', None)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed xArm6 asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        try:
            if planner_seed is not None:
                planner_seed(seed)
            # Equivalent to official run.py --reward-mode sparse for PlugCharger,
            # whose native task supports no dense reward; retain dense elsewhere.
            reward_mode = 'sparse' if task_id == 'PlugCharger-v1' else 'dense'
            env = gym.make(task_id, robot_uids=ROBOT, num_envs=1, obs_mode='rgb', control_mode='pd_joint_pos',
                reward_mode=reward_mode, sim_backend='physx_cpu', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=int(request['max_steps']))
            validate_controller(env.unwrapped, assets)
            recording = RecordingEnv(env, buffer, seed)
            try:
                result = solve(recording, seed=seed, debug=False, vis=False)
            except CandidateStop as exc:
                if not exc.success:
                    raise
            else:
                if isinstance(result, (int, np.integer)) and result == -1:
                    raise CandidateStop('motion_plan_failed')
                if not recording.success:
                    raise CandidateStop('native_task_failure')
            quality = dict(native_success=True, native_success_definition='ManiSkill evaluate/info.success',
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER, solver_module=solve.__module__,
                robot_id=ROBOT, sim_backend='physx_cpu', reward_mode=reward_mode,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True, 'mplib_global': planner_seed is not None},
                initialization='native reset(seed), initial full state recorded in state__ fields')
            return buffer.finish(), profile(env.unwrapped), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
