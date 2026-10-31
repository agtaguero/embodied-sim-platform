"""Exact 8D joint-delta replay under current native LiftPegUpright physics, without state forcing."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from ..native_maniskill import observation_frame
from ..source_replay import selected_episode
from .assets import DEPENDENCIES, DEPENDENCY_METADATA, verify_assets
from .source import HORIZON, MODE, PROVIDER, definition, load_episode, verify_source

ARM = [f'panda_joint{i}' for i in range(1, 8)]
FINGERS = ['panda_finger_joint1', 'panda_finger_joint2']
NATIVE_SUCCESS = ("ManiSkill LiftPegUpright evaluate/info.success: "
                  "e = matrix_to_euler_angles(quaternion_to_matrix(peg.pose.q), 'XYZ')[:,2]; "
                  "abs(abs(e)-pi/2) < 0.08 AND abs(peg z-0.12) < 0.005 metres; "
                  "no grasp, static or velocity predicate")
TASK_STATE_POLICY = ('procedural two-color peg half_size=[0.12,0.025,0.025], no target actor; '
                     'source initial peg XY in [-0.1,0.1], z=0.025, q=euler2quat(pi/2,0,0); '
                     'restore peg, table-workspace and Panda full physical state once; '
                     'reward recomputes orientation, height, TCP distance and grasp each step, max3; '
                     'no persistent task reward history; official arm/gripper use_target=False '
                     'and interpolate=False require no controller history')


class StructuralReplayError(RuntimeError):
    """A recorded execution error stops this provider's entire native batch."""


def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None):
    def checked_emit(kind, **fields):
        emit(kind, **fields)
        # generation_loop emits after its exception handler. Raising here keeps
        # the real rejected ledger entry and fails the worker before candidate2.
        if kind == 'candidate' and fields.get('reason') == 'native_execution_error':
            raise StructuralReplayError('LiftPegUpright replay stopped after native_execution_error: '
                                        + fields.get('detail', ''))
    return generation_loop(spec, output_dir, checked_emit, candidate, torch=torch)


def native_controller_types():
    from mani_skill.agents.controllers.pd_joint_pos import (
        PDJointPosController, PDJointPosControllerConfig,
        PDJointPosMimicController, PDJointPosMimicControllerConfig,
    )
    return (PDJointPosController, PDJointPosControllerConfig,
            PDJointPosMimicController, PDJointPosMimicControllerConfig)


def validate_native(native, assets):
    agent = native.agent
    arm_type, arm_config_type, gripper_type, gripper_config_type = native_controller_types()
    urdf = Path(assets['robot']['urdf_path'])
    if (agent.uid != 'panda' or native.control_mode != MODE or agent.control_mode != MODE
            or native.obs_mode != 'rgb' or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM or agent.ee_link_name != 'panda_hand_tcp'
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM + FINGERS
            or Path(agent.urdf_path).resolve() != urdf or urdf.name != 'panda_v2.urdf'
            or float(native.control_freq) != 20 or float(native.sim_freq) != 100):
        raise ValueError('LiftPegUpright joint replay native embodiment/controller/GPU/frequency differs')
    space = native.single_action_space
    if (tuple(space.shape) != (8,) or np.dtype(space.dtype) != np.dtype('float32')
            or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('LiftPegUpright joint replay native action space differs')
    control = agent.controller
    if (list(control.controllers) != ['arm', 'gripper']
            or dict(control.action_mapping) != {'arm': (0, 7), 'gripper': (7, 8)}):
        raise ValueError('LiftPegUpright joint replay native command order differs')
    arm, gripper = control.controllers['arm'], control.controllers['gripper']
    config = arm.config
    if (type(arm) is not arm_type or type(config) is not arm_config_type
            or list(config.joint_names) != ARM
            or not config.use_delta or config.use_target or config.interpolate or not config.normalize_action
            or config.drive_mode != 'force'
            or not np.all(np.asarray(config.lower) == -.1) or not np.all(np.asarray(config.upper) == .1)
            or not np.all(np.asarray(config.stiffness) == 1000)
            or not np.all(np.asarray(config.damping) == 100)
            or not np.all(np.asarray(config.force_limit) == 100)
            or not np.all(np.asarray(config.friction) == 0)):
        raise ValueError('LiftPegUpright joint replay official measured-qpos joint delta mapping differs')
    config = gripper.config
    if (type(gripper) is not gripper_type
            or type(config) is not gripper_config_type
            or list(config.joint_names) != FINGERS or not config.normalize_action
            or config.use_delta or config.use_target or config.interpolate or config.drive_mode != 'force'
            or config.lower != -.01 or config.upper != .04
            or not np.all(np.asarray(config.stiffness) == 1000)
            or not np.all(np.asarray(config.damping) == 100)
            or not np.all(np.asarray(config.force_limit) == 100)
            or not np.all(np.asarray(config.friction) == 0)
            or config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('LiftPegUpright joint replay native absolute mimic gripper differs')


def checked_state(state, layout):
    if set(state) != {'actors', 'articulations'}:
        raise ValueError('LiftPegUpright replay native full state categories differ')
    leaves = {category + '/' + key: array(value)
              for category, values in state.items() for key, value in values.items()}
    if set(leaves) != set(layout):
        raise ValueError('LiftPegUpright replay native full state fields differ')
    if any(value.shape != (1, layout[key]) or value.dtype != np.float32 for key, value in leaves.items()):
        raise ValueError('LiftPegUpright replay native full state requires singleton float32 batch')
    return leaves


def run_episode(env, actions, initial, episode, buffer, *, capture=observation_frame):
    native = env.unwrapped
    layout = definition()['state_layout']
    source_state = checked_state(initial, layout)
    env.reset(seed=episode['seed'])
    checked_state(native.get_state_dict(), layout)
    # Restore the complete source peg, table and Panda state exactly once.
    # Native reset can randomize differently; never reconstruct or repair the peg pose.
    native.set_state_dict(initial)  # The only state restoration in this candidate.
    restored = checked_state(native.get_state_dict(), layout)
    max_error = max(float(np.max(np.abs(restored[key] - source_state[key]))) for key in layout)
    if max_error > 1e-6:
        raise ValueError('LiftPegUpright native initial state differs after restoration: ' + str(max_error))
    obs = native.get_obs()
    if bool(scalar(native.evaluate()['success'])):
        raise CandidateStop('initial_state_success')
    buffer.reset(capture(env, obs))
    out_of_range = 0
    for raw in actions:
        buffer.check()
        if buffer.steps >= HORIZON:
            raise CandidateStop('native_horizon')
        command = array(raw)
        if command.dtype != np.float32 or command.shape != (8,):
            raise ValueError('LiftPegUpright replay command requires exact float32 8D source values')
        recorded = command.copy()
        # Metric only. Native controllers alone clip/scale seven joint deltas and the absolute gripper.
        out_of_range += int(np.any(np.abs(command) > 1))
        obs, reward, terminated, truncated, info = env.step(command)
        success = bool(scalar(info['success']))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        buffer.append({'command__environment_action': recorded}, capture(env, obs), float(scalar(reward)),
                      terminated or success, truncated and not success,
                      round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
        if success:
            return buffer.finish(), {'out_of_range_transitions': out_of_range,
                                     'initial_state_max_abs_error': max_error}
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
    raise CandidateStop('source_actions_exhausted_without_native_success')


def profile(native, assets):
    return {'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'robot_id': 'panda', 'control_mode': MODE,
            'control_frequency_hz': float(native.control_freq), 'physics_frequency_hz': float(native.sim_freq),
            'observation_mode': 'rgb+proprioception', 'camera_resolution': [128, 128],
            'observation_fields': {'rgb_*': {'layout': 'HWC', 'dtype': 'uint8', 'channels': 'RGB'},
                'qpos': {'joint_order': ARM + FINGERS, 'units': ['rad'] * 7 + ['m'] * 2},
                'qvel': {'joint_order': ARM + FINGERS, 'units': ['rad/s'] * 7 + ['m/s'] * 2}},
            'command_fields': {'environment_action': {
                'order': ARM + ['gripper_mimic'],
                'dtype': 'float32', 'units': ['raw_normalized_requested'] * 8,
                'mode': 'native pd_joint_delta_pos; exact source command',
                'declared_native_box': [-1, 1], 'raw_commands_may_exceed_declared_box': True,
                'recording_clipping': False, 'action_conversion': False,
                'arm_mapping': 'measured qpos + 0.1 * native clip(command,-1,1) radians; use_target=False',
                'gripper_mapping': '0.015 + 0.025 * native clip(command,-1,1) metres; finger2 mimics finger1',
                'applied_at': 'one native env.step per transition'}},
            'runtime_dependency_versions': {name: item['version'] for name, item in assets['runtime_dependencies'].items()},
            'state_fields_scope': 'complete privileged native get_state_dict; excluded from policy observations',
            'state_fields_layout': definition()['state_layout'],
            'task_state_policy': TASK_STATE_POLICY,
            'native_success_definition': NATIVE_SUCCESS,
            'end_condition': 'first current native success; otherwise native horizon 50 or request budget; T+1 terminal frame'}


def generate(spec, output_dir, emit):
    source = verify_source(spec)
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official LiftPegUpright joint replay requires ManiSkill 3.0.1')
    assets = verify_assets(execution['liftpeg_joint_replay_assets'])
    package = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    if (package != Path(assets['package_root']) or Path(execution['asset_root']).resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('LiftPegUpright replay imported a different frozen runtime')
    os.environ['MS_ASSET_DIR'] = execution['asset_root']
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['cache_root']) / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    for distribution, module_name in {**DEPENDENCIES, **DEPENDENCY_METADATA}.items():
        module = importlib.import_module(module_name)
        expected_root = Path(assets['runtime_dependencies'][distribution]['module_root'])
        if Path(module.__file__).resolve().parent != expected_root:
            raise ValueError('LiftPegUpright joint replay imported native dependency from a different installed source: ' + distribution)
    if np.__version__ != '1.26.4':
        raise ValueError('LiftPegUpright joint replay imported a different generation NumPy version')
    if Path(importlib.import_module('mani_skill').__file__).resolve().parent != package:
        raise ValueError('LiftPegUpright joint replay imported a different ManiSkill package')
    from lxml import etree
    if Path(etree.__file__).resolve().parent != Path(assets['runtime_dependencies']['lxml']['module_root']):
        raise ValueError('LiftPegUpright joint replay imported a different lxml binary')
    task = task_metadata(recipe['task_id'])
    _verify_native_task(task, REGISTERED_ENVS[recipe['task_id']])
    if not torch.cuda.is_available():
        raise ValueError('LiftPegUpright source replay requires native GPU simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(Path(execution['asset_root']))
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('LiftPegUpright source replay cannot download assets: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        episode = selected_episode(spec, index)
        actions, initial = load_episode(source, episode)
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        env = None
        try:
            env = gym.make('LiftPegUpright-v1', num_envs=1, robot_uids='panda', obs_mode='rgb', control_mode=MODE,
                reward_mode='normalized_dense', reconfiguration_freq=1, sim_backend='physx_cuda',
                render_backend='gpu', render_mode=None, max_episode_steps=HORIZON,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'})
            native = env.unwrapped
            validate_native(native, assets)
            arrays, replay = run_episode(env, actions, initial, episode, buffer)
            quality = {'native_success': True, 'native_success_definition': NATIVE_SUCCESS, 'steps': buffer.steps,
                       'complete_episode': True, 'finite': True, 'reward_available': True, 'initial_state_success': False}
            provenance = {'provider': PROVIDER, 'source_id': source['source']['id'],
                'source_sha256': source['source']['sha256'], 'source_episode': episode['key'],
                'source_h5_sha256': source['files']['trajectory.h5']['sha256'],
                'source_family_policy': source['source']['source_family_policy'],
                'source_seed': episode['seed'], 'source_steps': len(actions), 'source_success_label': episode['source_success'],
                'source_metadata_sha256': source['files']['trajectory.json']['sha256'],
                'source_revision': source['source']['source_revision'],
                'official_demonstration_commit': source['source_metadata']['commit_info']['commit_id'],
                'source_archive_sha256': source['source']['archive']['sha256'],
                'runtime_version': '3.0.1', 'source_sim_backend': 'physx_cuda', 'replay_sim_backend': 'physx_cuda',
                'source_native_environments': 1024, 'replay_native_environments': 1,
                'initialization': source['source']['reset_policy'], 'initial_state_batch_shape': '[1, native_width]',
                'initial_state_restore_count': 1, 'initial_state_max_abs_error': replay['initial_state_max_abs_error'],
                'state_forcing_after_initialization': False, 'generation_method': 'SOURCE_REPLAY',
                'task_state_policy': TASK_STATE_POLICY,
                'scene_augmentation': False, 'raw_action_recording': True, 'recording_clipping': False,
                'action_conversion': False, 'source_controller_clipped_transitions': replay['out_of_range_transitions'],
                'native_arm_controller': 'PDJointPosController; current measured qpos plus scaled joint delta',
                'horizon': HORIZON, 'reward_mode': 'normalized_dense',
                'compatibility_scope': 'current ManiSkill 3.0.1 singleton first-success replay; not historical physics/reward/visual equivalence',
                'camera_boundary': 'current native base_camera pose retained with 128x128 minimal shader RGB; historical coordinates match but no image equivalence asserted',
                'historical_task_boundary': 'historical baab60e and current v3.0.1 agree for eight audited task methods including executable Euler XYZ index2/height success and reward max3; table renderer AABB versus saved constants differs; no whole-scene physics/reward/RGB equivalence'}
            return arrays, profile(native, assets), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return fail_fast_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
