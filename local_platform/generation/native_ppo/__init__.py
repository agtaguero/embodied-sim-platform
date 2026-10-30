"""Official PPO state-policy rollout for one fixed PickCube/Panda combination."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..native_maniskill import RecordingEnv, _runtime_paths, observation_frame
from .assets import REVISION, verify_assets
from .official import load_policy

PROVIDER = 'maniskill_official_ppo'
RECIPE_ID = 'maniskill.PickCube-v1.panda.ppo.pd_joint_delta_pos.v1'
ARM_JOINTS = [f'panda_joint{i}' for i in range(1, 8)]
FINGER_JOINTS = ['panda_finger_joint1', 'panda_finger_joint2']
STATE_FIELDS = [('agent.qpos', 9), ('agent.qvel', 9), ('extra.is_grasped', 1),
                ('extra.tcp_pose', 7), ('extra.goal_pos', 3), ('extra.obj_pose', 7),
                ('extra.tcp_to_obj_pos', 3), ('extra.obj_to_goal_pos', 3)]
HORIZON = 50


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 42) or state.dtype != np.float32:
        raise ValueError('PPO requires the native float32 state with shape (1, 42)')
    return state[0].copy()


def normalized_command(action):
    command = array(action)
    if command.shape != (1, 8) or not np.issubdtype(command.dtype, np.floating):
        raise ValueError('PPO requires actor_mean with shape (1, 8)')
    # The native controller clips each normalized component before scaling. Do
    # this explicitly for RecordingEnv while retaining the same physical input.
    return np.clip(command[0], -1, 1).astype(np.float32)


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    frame['obs__policy_state'] = state
    return frame


def validate_native(native, assets):
    agent = native.agent
    if (agent.uid != 'panda' or native.control_mode != 'pd_joint_delta_pos'
            or native.obs_mode != 'state' or not native.gpu_sim_enabled
            or native.num_envs != 1 or list(agent.arm_joint_names) != ARM_JOINTS
            or [j.name for j in agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])):
        raise ValueError('PPO native state, robot or GPU environment differs')
    space = native.single_action_space
    if (tuple(space.shape) != (8,) or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('PPO native normalized action space differs')
    control = agent.controller
    if (list(control.controllers) != ['arm', 'gripper']
            or dict(control.action_mapping) != {'arm': (0, 7), 'gripper': (7, 8)}):
        raise ValueError('PPO controller component order differs')
    for key, joints, bounds, delta in [('arm', ARM_JOINTS, (-.1, .1), True),
                                       ('gripper', FINGER_JOINTS, (-.01, .04), False)]:
        config = control.controllers[key].config
        if (list(config.joint_names) != joints or not config.normalize_action
                or config.use_delta != delta or config.use_target or config.interpolate
                or config.drive_mode != 'force'
                or not np.all(np.asarray(config.lower) == bounds[0])
                or not np.all(np.asarray(config.upper) == bounds[1])):
            raise ValueError('PPO native delta-arm/absolute-gripper mapping differs')
    gripper = control.controllers['gripper']
    if (gripper.config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('PPO native Panda gripper mimic differs')


def profile(native):
    offset, fields = 0, []
    for field, width in STATE_FIELDS:
        fields.append({'field': field, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    return dict(benchmark_id='maniskill', backend_id='sapien', robot_id='panda',
        control_mode='pd_joint_delta_pos', control_frequency_hz=float(native.control_freq),
        physics_frequency_hz=float(native.sim_freq), observation_mode='state+recorded_rgb+proprioception',
        camera_resolution=[128, 128],
        observation_fields={'policy_state': {'dimension': 42, 'dtype': 'float32', 'fields_in_order': fields,
            'ordering': 'native get_obs state flatten insertion order; no sorting or normalization',
            'poses': 'world xyz metres plus quaternion wxyz; position differences in world frame',
            'policy_input': True},
            'rgb_*': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255], 'policy_input': False},
            'qpos': {'joint_order': ARM_JOINTS + FINGER_JOINTS, 'units': ['rad'] * 7 + ['m'] * 2, 'policy_input': False},
            'qvel': {'joint_order': ARM_JOINTS + FINGER_JOINTS, 'units': ['rad/s'] * 7 + ['m/s'] * 2, 'policy_input': False}},
        command_fields={'environment_action': {'joint_order': ARM_JOINTS + ['gripper_mimic_normalized'],
            'units': ['normalized_-1_1'] * 8, 'normalize_action': True,
            'arm_mapping': 'measured qpos + 0.1 * normalized command radians; use_target=False',
            'gripper_mapping': 'absolute finger target = 0.015 + 0.025 * normalized command metres; finger2 mimics finger1',
            'policy_output': 'deterministic official actor_mean; finite checked then clipped [-1,1] as native controller does',
            'applied_at': 'one native env.step per transition'}},
        state_fields_scope='privileged native get_state_dict; policy uses only native 42D state',
        state_fields_layout={'actors_*': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_*': 'world root pose/velocity, qpos and qvel in observation joint order'},
        end_condition='first native success with complete terminal frame; otherwise native horizon 50 or request budget',
        official_evaluation_difference='platform stops at first native success; official script evaluates 50 steps with ignore_terminations',
        official_demonstration_commit='baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
        compatibility_scope='new rollout under fixed ManiSkill 3.0.1, not replication of historical 1024-environment evaluation')


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    expected = dict(task_id='PickCube-v1', robot_id='panda', method='POLICY_ROLLOUT',
                    control_mode='pd_joint_delta_pos', backend_id='sapien', provider=PROVIDER)
    if any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Unregistered official PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official PPO requires fixed ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_native_assets'])
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('PPO runtime asset/source roots differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    task = task_metadata('PickCube-v1')
    _verify_native_task(task, REGISTERED_ENVS['PickCube-v1'])
    if not torch.cuda.is_available():
        raise ValueError('Official PPO requires available GPU simulation and policy device')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('PickCube-v1', robot_uids='panda', num_envs=1, obs_mode='state',
                control_mode='pd_joint_delta_pos', reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            validate_native(native, assets)
            policy.to(native.device)
            recording = RecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            try:
                while True:
                    buffer.check()
                    policy_state(obs)
                    with torch.no_grad():
                        action = policy.actor_mean(obs)
                    obs, _, _, _, _ = recording.step(normalized_command(action))
            except CandidateStop as exc:
                if not exc.success:
                    raise
            quality = dict(native_success=True, native_success_definition='ManiSkill evaluate/info.success',
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], checkpoint_revision=REVISION,
                official_demonstration_commit='baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                policy_loading='unchanged layer_init+Agent AST from hash-verified complete official v3.0.1 source; strict checkpoint load',
                robot_id='panda', sim_backend='physx_cuda', policy_observation_mode='state', policy_state_dimension=42,
                deterministic_actor=True, normalized_action_clipping=True, horizon=HORIZON,
                reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return buffer.finish(), profile(native), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
