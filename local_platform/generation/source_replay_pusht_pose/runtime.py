"""Exact 6D EE-pose replay under current native PushT physics, without state forcing."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from ..native_maniskill import observation_frame
from ..source_replay import selected_episode
from .assets import DEPENDENCIES, verify_assets
from .source import HORIZON, MODE, PROVIDER, definition, load_episode, verify_source

ARM = [f'panda_joint{i}' for i in range(1, 8)]
NATIVE_SUCCESS = 'ManiSkill PushT evaluate/info.success: pseudo_render_intersection() >= 0.90 only'
TASK_STATE_POLICY = ('official reset constructs fixed goal transforms, 64x64 pseudo-render masks and goal actors; '
                     'verify source goals agree within 1e-5 metres/native values; restore exact source state once; '
                     'retain unsaved task attributes unchanged, without repair or geometric acceptance')
# These task attributes are absent from get_state_dict. The official source is
# pinned separately; these snapshots check reset/restore consistency, not success.
TASK_ARRAY_SHAPES = {'goal_offset': (2,), 'ee_starting_pos2D': (3,), 'ee_starting_pos3D': (3,),
                     'center_of_mass': (2,), 'world_to_goal_trans': (3, 3),
                     'uv_grid': (2, 64, 64), 'homo_uv': (3, 64, 64), 'tee_render': (64, 64)}
TASK_CONSTANTS = {'goal_z_rot': 5 * np.pi / 3, 'intersection_thresh': .90, 'res': 64,
                  'uv_half_width': .15, 'T_mass': .8, 'T_dynamic_friction': 3,
                  'T_static_friction': 3, 'tee_spawnbox_xlength': .2, 'tee_spawnbox_ylength': .3,
                  'tee_spawnbox_xoffset': -.1, 'tee_spawnbox_yoffset': -.1, 'robot_init_qpos_noise': .02}


class StructuralReplayError(RuntimeError):
    """A recorded execution error stops this provider's entire native batch."""


def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None):
    def checked_emit(kind, **fields):
        emit(kind, **fields)
        # generation_loop emits after its exception handler. Raising here keeps
        # the real rejected ledger entry and fails the worker before candidate2.
        if kind == 'candidate' and fields.get('reason') == 'native_execution_error':
            raise StructuralReplayError('PushT replay stopped after native_execution_error: '
                                        + fields.get('detail', ''))
    return generation_loop(spec, output_dir, checked_emit, candidate, torch=torch)


def validate_native(native, assets):
    agent = native.agent
    urdf = Path(assets['robot']['urdf_path'])
    if (agent.uid != 'panda_stick' or native.control_mode != MODE or agent.control_mode != MODE
            or native.obs_mode != 'rgb' or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM or agent.ee_link_name != 'panda_hand_tcp'
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM
            or Path(agent.urdf_path).resolve() != urdf or urdf.name != 'panda_stick.urdf'
            or float(native.control_freq) != 20 or float(native.sim_freq) != 100):
        raise ValueError('PushT pose replay native PandaStick/controller/GPU/frequency differs')
    space = native.single_action_space
    if (tuple(space.shape) != (6,) or np.dtype(space.dtype) != np.dtype('float32')
            or not np.all(np.asarray(space.low) == -1) or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('PushT pose replay native action space differs')
    control = agent.controller
    if list(control.controllers) != ['arm'] or dict(control.action_mapping) != {'arm': (0, 6)}:
        raise ValueError('PushT pose replay requires arm-only six-dimensional commands')
    arm = control.controllers['arm']
    config = arm.config
    if (type(arm).__name__ != 'PDEEPoseController' or list(config.joint_names) != ARM
            or config.frame != 'root_translation:root_aligned_body_rotation'
            or not config.use_delta or config.use_target or config.interpolate or not config.normalize_action
            or config.root_link_name is not None or config.ee_link != 'panda_hand_tcp'
            or config.drive_mode != 'force' or config.pos_lower != -.1 or config.pos_upper != .1
            or config.rot_lower != -.1 or config.rot_upper != .1
            or not np.all(np.asarray(config.stiffness) == 1000)
            or not np.all(np.asarray(config.damping) == 100)
            or not np.all(np.asarray(config.force_limit) == 100)
            or not np.all(np.asarray(config.friction) == 0)
            or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
            or Path(config.urdf_path).resolve() != urdf or not arm.kinematics.use_gpu_ik):
        raise ValueError('PushT pose replay official EE frame/rotation/GPU IK differs')


def checked_state(state, layout):
    if set(state) != {'actors', 'articulations'}:
        raise ValueError('PushT replay native full state categories differ')
    leaves = {category + '/' + key: array(value)
              for category, values in state.items() for key, value in values.items()}
    if set(leaves) != set(layout):
        raise ValueError('PushT replay native full state fields differ')
    if any(value.shape != (1, layout[key]) or value.dtype != np.float32 for key, value in leaves.items()):
        raise ValueError('PushT replay native full state requires singleton float32 batch')
    return leaves


def task_snapshot(native):
    """Read-only native task state, without recreating its pseudo-render algorithm."""
    values = {name: array(getattr(native, name)) for name in (*TASK_ARRAY_SHAPES, *TASK_CONSTANTS)}
    if any(values[name].shape != shape for name, shape in TASK_ARRAY_SHAPES.items()):
        raise ValueError('PushT native fixed task array shapes differ')
    if any(values[name].shape != () or abs(float(values[name]) - expected) > 1e-12
           for name, expected in TASK_CONSTANTS.items()):
        raise ValueError('PushT native task constants differ')
    for name, expected in {'goal_offset': [-.156, -.1], 'ee_starting_pos2D': [-.321, .284, .001],
                           'ee_starting_pos3D': [-.321, .284, .024], 'center_of_mass': [0, .0375]}.items():
        if not np.allclose(values[name], expected, rtol=0, atol=1e-7):
            raise ValueError('PushT native fixed goal constants differ')
    return values


def check_fixed_goals(reset_state, source_state):
    # Historical1024 GPU offsets introduce a few micrometres of rounding.
    # Reject incompatible goals, but never snap source actors or adjust masks.
    errors = {key: float(np.max(np.abs(reset_state['actors/' + key] - source_state['actors/' + key])))
              for key in ('goal_Tee', 'goal_ee')}
    if any(error > 1e-5 for error in errors.values()):
        raise ValueError('PushT source fixed goal disagrees with native reset: ' + str(errors))
    return errors


def run_episode(env, actions, initial, episode, buffer, *, capture=observation_frame):
    native = env.unwrapped
    layout = definition()['state_layout']
    source_state = checked_state(initial, layout)
    env.reset(seed=episode['seed'])
    fixed_task = task_snapshot(native)
    reset_state = checked_state(native.get_state_dict(), layout)
    fixed_goal_errors = check_fixed_goals(reset_state, source_state)
    native.set_state_dict(initial)  # Includes exact source PandaStick root; no hardcoded base pose.
    restored_task = task_snapshot(native)
    if any(not np.array_equal(restored_task[key], value) for key, value in fixed_task.items()):
        raise ValueError('PushT native unsaved task attributes changed during initial state restore')
    restored = checked_state(native.get_state_dict(), layout)
    max_error = max(float(np.max(np.abs(restored[key] - source_state[key]))) for key in layout)
    if max_error > 1e-6:
        raise ValueError('PushT native initial state differs after restoration: ' + str(max_error))
    obs = native.get_obs()
    if bool(scalar(native.evaluate()['success'])):
        raise CandidateStop('initial_state_success')
    buffer.reset(capture(env, obs))
    out_of_range, rotation_projected = 0, 0
    for raw in actions:
        buffer.check()
        if buffer.steps >= HORIZON:
            raise CandidateStop('native_horizon')
        command = array(raw)
        if command.dtype != np.float32 or command.shape != (6,):
            raise ValueError('PushT replay command requires exact float32 6D source values')
        recorded = command.copy()
        # Metrics only. Never clip/project the command before native processing.
        radial = bool(np.linalg.norm(command[3:6]) > 1)
        rotation_projected += int(radial)
        out_of_range += int(np.any(np.abs(command[:3]) > 1) or radial)
        obs, reward, terminated, truncated, info = env.step(command)
        success = bool(scalar(info['success']))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        buffer.append({'command__environment_action': recorded}, capture(env, obs), float(scalar(reward)),
                      terminated or success, truncated and not success,
                      round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
        if success:
            return buffer.finish(), {'out_of_range_transitions': out_of_range,
                                     'rotation_radial_projection_transitions': rotation_projected,
                                     'initial_state_max_abs_error': max_error,
                                     'fixed_goal_reset_max_abs_error': fixed_goal_errors,
                                     'unsaved_task_attributes_unchanged': True}
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
    raise CandidateStop('source_actions_exhausted_without_native_success')


def profile(native, assets):
    return {'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'robot_id': 'panda_stick', 'control_mode': MODE,
            'control_frequency_hz': float(native.control_freq), 'physics_frequency_hz': float(native.sim_freq),
            'observation_mode': 'rgb+proprioception', 'camera_resolution': [128, 128],
            'observation_fields': {'rgb_*': {'layout': 'HWC', 'dtype': 'uint8', 'channels': 'RGB'},
                'qpos': {'joint_order': ARM, 'units': ['rad'] * 7},
                'qvel': {'joint_order': ARM, 'units': ['rad/s'] * 7}},
            'command_fields': {'environment_action': {
                'order': ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z',
                          'delta_rotation_x', 'delta_rotation_y', 'delta_rotation_z'],
                'dtype': 'float32', 'units': ['raw_normalized_requested'] * 6,
                'mode': 'native pd_ee_delta_pose; exact source command',
                'declared_native_box': [-1, 1], 'raw_commands_may_exceed_declared_box': True,
                'recording_clipping': False, 'action_conversion': False,
                'frame': 'root_translation:root_aligned_body_rotation',
                'translation_mapping': 'native componentwise clip to [-1,1], then scale by +0.1 metres',
                'rotation_mapping': 'native r/max(1,L2norm(r)) multiplied by actual rot_lower=-0.1; no adapter projection',
                'gripper': False,
                'ik': 'official GPU delta Jacobian Levenberg-Marquardt solve; damping0.0001, alpha1; use_target=False',
                'rotation_execution': 'scaled 6D delta goes directly to GPU delta IK; no adapter Euler/quaternion conversion',
                'applied_at': 'one native env.step per transition'}},
            'ik_dependency_versions': {name: item['version'] for name, item in assets['ik_dependencies'].items()},
            'state_fields_scope': 'complete privileged five-leaf native get_state_dict; fixed task transforms/masks are not serialized; excluded from policy observations',
            'task_extra_state_policy': TASK_STATE_POLICY,
            'state_fields_layout': definition()['state_layout'],
            'native_success_definition': NATIVE_SUCCESS,
            'end_condition': 'first current native success; otherwise native horizon 100 or request budget; T+1 terminal frame'}


def generate(spec, output_dir, emit):
    source = verify_source(spec)
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official PushT pose replay requires ManiSkill 3.0.1')
    assets = verify_assets(execution['pusht_pose_replay_assets'])
    package = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    if (package != Path(assets['package_root']) or Path(execution['asset_root']).resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('PushT replay imported a different frozen runtime')
    os.environ['MS_ASSET_DIR'] = execution['asset_root']
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['cache_root']) / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from lxml import etree
    from transforms3d import euler
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    for distribution, module_name in DEPENDENCIES.items():
        module = importlib.import_module(module_name)
        expected_root = Path(assets['ik_dependencies'][distribution]['module_root'])
        if Path(module.__file__).resolve().parent != expected_root:
            raise ValueError('PushT pose replay imported IK dependency from a different installed source: ' + distribution)
    if Path(etree.__file__).resolve().parent != Path(assets['ik_dependencies']['lxml']['module_root']):
        raise ValueError('PushT pose replay imported a different lxml binary')
    if Path(euler.__file__).resolve().parent != Path(assets['ik_dependencies']['transforms3d']['module_root']):
        raise ValueError('PushT pose replay imported a different native goal-rotation dependency')
    task = task_metadata(recipe['task_id'])
    _verify_native_task(task, REGISTERED_ENVS[recipe['task_id']])
    if not torch.cuda.is_available():
        raise ValueError('PushT source replay requires native GPU simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(Path(execution['asset_root']))
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('PushT source replay cannot download assets: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        episode = selected_episode(spec, index)
        actions, initial = load_episode(source, episode)
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        env = None
        try:
            env = gym.make('PushT-v1', num_envs=1, robot_uids='panda_stick', obs_mode='rgb', control_mode=MODE,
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
                'task_extra_state_policy': TASK_STATE_POLICY,
                'fixed_goal_reset_max_abs_error': replay['fixed_goal_reset_max_abs_error'],
                'unsaved_task_attributes_unchanged': replay['unsaved_task_attributes_unchanged'],
                'task_attribute_repair': False,
                'scene_augmentation': False, 'raw_action_recording': True, 'recording_clipping': False,
                'action_conversion': False, 'source_controller_clipped_transitions': replay['out_of_range_transitions'],
                'source_rotation_radial_projection_transitions': replay['rotation_radial_projection_transitions'],
                'native_ik': 'GPU delta Levenberg-Marquardt, lambda1e-4, alpha1; no adapter IK',
                'horizon': HORIZON, 'reward_mode': 'normalized_dense',
                'compatibility_scope': 'current ManiSkill 3.0.1 first-success replay; not historical physics equivalence'}
            return arrays, profile(native, assets), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return fail_fast_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
