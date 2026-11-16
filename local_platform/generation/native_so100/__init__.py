"""Official SO100 PickCube expert with six absolute revolute-joint commands."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, generation_loop
from ..maniskill_shared.common import RecordingEnv, _runtime_paths
from .assets import JOINTS, verify_assets

TASK = 'PickCubeSO100-v1'
PROVIDER = 'maniskill_so100_motionplanning'


def validate_controller(native, assets):
    agent = native.agent
    joints = list(agent.robot.get_active_joints())
    if agent.uid != 'so100' or [j.name for j in joints] != JOINTS or any('revolute' not in str(j.type) for j in joints):
        raise ValueError('SO100 native joint order/type differs')
    if Path(agent.urdf_path).resolve() != Path(assets['urdf_path']).resolve():
        raise ValueError('SO100 native URDF differs from frozen assets')
    controller = agent.controller
    config = controller.config
    if (list(config.joint_names) != JOINTS or config.normalize_action or config.use_delta or config.use_target
            or config.interpolate or config.drive_mode != 'force' or config.lower is not None or config.upper is not None):
        raise ValueError('SO100 requires unnormalized absolute native joint positions')
    for name, expected in [('stiffness', 1000), ('damping', 100), ('force_limit', 100), ('friction', 0)]:
        if not np.all(np.broadcast_to(getattr(config, name), (6,)) == expected):
            raise ValueError('SO100 native drive configuration differs: ' + name)
    limits = np.asarray(assets['joint_limits_rad'])
    space = native.single_action_space
    if (tuple(space.shape) != (6,) or not np.allclose(space.low, limits[:, 0], rtol=0, atol=1e-6)
            or not np.allclose(space.high, limits[:, 1], rtol=0, atol=1e-6)):
        raise ValueError('SO100 absolute action bounds differ from URDF limits')


def profile(native):
    return dict(benchmark_id='maniskill', backend_id='sapien', robot_id='so100',
        control_mode='pd_joint_pos', control_frequency_hz=float(native.control_freq),
        physics_frequency_hz=float(native.sim_freq), observation_mode='rgb+proprioception', camera_resolution=[128,128],
        observation_fields={'rgb_*': {'layout':'HWC','channels':'RGB','dtype':'uint8','range':[0,255]},
            'qpos':{'joint_order':JOINTS,'units':['rad']*6,'frame':'native articulation joint coordinates'},
            'qvel':{'joint_order':JOINTS,'units':['rad/s']*6}},
        command_fields={'environment_action':{'joint_order':JOINTS,'mode':'absolute_joint_position',
            'units':['rad']*6,'gripper_mapping':'sixth command is the native gripper revolute joint angle in radians',
            'applied_at':'one native env.step per transition'}},
        state_fields_scope='privileged native get_state_dict, excluded from policy observations',
        state_fields_layout={'actors_*':'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_*':'world root xyz(m), quaternion(wxyz), root linear velocity(m/s), root angular velocity(rad/s), six qpos(rad), six qvel(rad/s)',
            'static_actors':'native reset(seed) reconstructs fixed table and ground'},
        end_condition='first native success; complete terminal frame retained')


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if (recipe['task_id'] != TASK or recipe['provider'] != PROVIDER or recipe['robot_id'] != 'so100'
            or recipe['method'] != 'SCRIPT_PLANNER' or recipe['control_mode'] != 'pd_joint_pos'):
        raise ValueError('Unregistered SO100 task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('SO100 expert requires pinned ManiSkill 3.0.1')
    assets = verify_assets(execution['so100_native_assets'])
    installed_root = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    if installed_root != Path(assets['package_root']):
        raise ValueError('SO100 asset/source root differs from the installed distribution')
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
    torch.set_num_threads(assigned_cpu_threads())
    solve = importlib.import_module('mani_skill.examples.motionplanning.so100.solutions.pick_cube').solve
    planner_seed = getattr(pymp, 'set_global_seed', None)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed SO100 asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        try:
            if planner_seed is not None:
                planner_seed(seed)
            env = gym.make(TASK, num_envs=1, obs_mode='rgb', control_mode='pd_joint_pos',
                reward_mode=task['default_reward_mode'], sim_backend='physx_cpu', render_backend='gpu', render_mode=None,
                sensor_configs={'width':128,'height':128,'shader_pack':'minimal'}, max_episode_steps=int(request['max_steps']))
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
            provenance = dict(backend='SAPIEN',runtime_version='3.0.1',provider=PROVIDER,solver_module=solve.__module__,
                seed_scope={'environment':True,'python':True,'numpy':True,'torch':True,'mplib_global':planner_seed is not None},
                initialization='native reset(seed), initial full state recorded in state__ fields')
            return buffer.finish(), profile(env.unwrapped), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
