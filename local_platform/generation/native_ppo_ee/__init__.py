"""Fixed official PickCube PPO EE policies with exact raw-action submission."""
from __future__ import annotations

import importlib.metadata

from ..maniskill_shared import ppo_recording
from ..maniskill_shared.common import _runtime_paths, observation_frame
from ..maniskill_shared.ppo_panda import ARM_JOINTS as ARM_JOINTS
from ..maniskill_shared.ppo_panda import FINGER_JOINTS as FINGER_JOINTS
from ..maniskill_shared.ppo_panda import panda_profile, validate_ee
from ..maniskill_shared.ppo_recording import RawPolicyRecordingEnv
from ..maniskill_shared.ppo_runtime import PpoTrajectory, installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import generation_loop
from .assets import MODES, PARAMETERS, REVISION, verify_assets
from .policy import load_policy

HORIZON = PARAMETERS['horizon']

STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]

PROVIDER = 'maniskill_official_ppo_ee'


def policy_state(obs):
    return ppo_recording.policy_state(obs, PARAMETERS['state_dimension'], PARAMETERS['label'])


def capture(env, obs):
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    frame['obs__policy_state'] = policy_state(obs)
    return frame


def raw_command(action, mode):
    return ppo_recording.raw_command(action, mode, MODES, 'EE')


def validate_native(native, assets, mode):
    return validate_ee(native, assets, mode)


def profile(native, assets, mode):
    return panda_profile(native, assets, mode, PARAMETERS)


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='PickCube-v1', robot_id='panda', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items()):
        raise ValueError('Unregistered official EE PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official EE PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_ee_native_assets'], mode)
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='PickCube-v1',
        label='PickCube EE', runtime_paths=_runtime_paths, ik=True)
    policy = load_policy(assets, torch)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = PpoTrajectory(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='PickCube-v1', robot_id='panda', mode=mode, horizon=HORIZON)
            native = env.unwrapped
            validate_native(native, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            policy_rollout(recording, obs, policy, torch, buffer,
                policy_state=policy_state, command=lambda action: raw_command(action, mode))
            quality = dict(native_success=True, native_success_definition='ManiSkill evaluate/info.success',
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], metadata_sha256=assets['metadata']['sha256'],
                checkpoint_revision=REVISION, official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
                policy_loading='unchanged official v3.0.1 layer_init+Agent AST; strict tensor-only checkpoint load',
                robot_id='panda', control_mode=mode, sim_backend='physx_cuda', policy_observation_mode='state',
                policy_state_dimension=42, action_dimension=MODES[mode]['action_dimension'],
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='performed only by the unmodified official native controller',
                horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; complete single-environment evaluation, published through last native success')
            quality.update(buffer.outcome())
            return buffer.finish(), profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    with installed_assets_only(download_asset, 'PickCube EE'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
