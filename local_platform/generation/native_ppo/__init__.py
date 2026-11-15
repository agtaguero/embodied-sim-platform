"""Official PPO state-policy rollout for one fixed PickCube/Panda combination."""
from __future__ import annotations

import importlib.metadata

import numpy as np

from ..maniskill_shared.common import RecordingEnv, _runtime_paths, observation_frame
from ..maniskill_shared.ppo_panda import ARM_JOINTS as ARM_JOINTS
from ..maniskill_shared.ppo_panda import FINGER_JOINTS as FINGER_JOINTS
from ..maniskill_shared.ppo_panda import panda_profile, validate_joint
from ..maniskill_shared.ppo_runtime import installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import EpisodeBuffer, array, generation_loop
from .assets import PARAMETERS, REVISION, verify_assets
from .official import load_policy

PROVIDER = 'maniskill_official_ppo'
RECIPE_ID = 'maniskill.PickCube-v1.panda.ppo.pd_joint_delta_pos.v1'
STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]
HORIZON = PARAMETERS['horizon']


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
    return validate_joint(native, assets)


def profile(native):
    return panda_profile(native, {}, 'pd_joint_delta_pos', PARAMETERS)


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    expected = dict(task_id='PickCube-v1', robot_id='panda', method='POLICY_ROLLOUT',
                    control_mode='pd_joint_delta_pos', backend_id='sapien', provider=PROVIDER)
    if any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Unregistered official PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official PPO requires fixed ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_native_assets'])
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='PickCube-v1',
        label='PickCube', runtime_paths=_runtime_paths)
    policy = load_policy(assets, torch)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='PickCube-v1', robot_id='panda', mode='pd_joint_delta_pos', horizon=HORIZON)
            native = env.unwrapped
            validate_native(native, assets)
            policy.to(native.device)
            recording = RecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            policy_rollout(recording, obs, policy, torch, buffer,
                policy_state=policy_state, command=normalized_command)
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
    with installed_assets_only(download_asset, 'PickCube'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
