"""Three fixed official PokeCube PPO policies using native 54D state."""
from __future__ import annotations

import importlib.metadata

from ..maniskill_shared import ppo_recording
from ..maniskill_shared.common import _runtime_paths, observation_frame
from ..maniskill_shared.ppo_panda import panda_profile, validate_ee, validate_joint
from ..maniskill_shared.ppo_recording import RawPolicyRecordingEnv
from ..maniskill_shared.ppo_runtime import PpoTrajectory, installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import generation_loop
from .assets import MODES, PARAMETERS, REVISION, verify_assets
from .policy import load_policy

HORIZON = PARAMETERS['horizon']

PROVIDER = 'maniskill_official_ppo_poke'
NATIVE_SUCCESS = ('ManiSkill PokeCube evaluate/info.success: cube-goal xy Euclidean distance '
                  '< native goal_radius=0.05 metres AND agent.is_static(0.2); '
                  'grasp/alignment are reward fields, not additional success conditions')
STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]
STATE_FIELD_NOTES = {
    'extra.goal_pos': 'official self.peg.pose.p; this field contains the peg position',
    'extra.tcp_to_peg_pos': 'self.peg.pose.p - self.agent.tcp.pose.p',
    'extra.peg_to_cube_pos': 'self.cube.pose.p - self.peg.pose.p',
    'extra.cube_to_goal_pos': 'self.goal_region.pose.p - self.cube.pose.p',
    'extra.peghead_to_cube_pos': '(self.peg.pose.p + [0.12, 0, 0]) - self.cube.pose.p; '
        'official peg_head_pos uses the direct world offset, without rotation',
}


def policy_state(obs):
    return ppo_recording.policy_state(obs, 54, 'PokeCube')


def raw_command(action, mode):
    return ppo_recording.raw_command(action, mode, MODES, 'PokeCube')


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    frame['obs__policy_state'] = state
    return frame


def profile(native, assets, mode):
    # Reuse physical recording/controller descriptions, replacing task-specific
    # state and publication fields in this fresh dictionary only.
    result = panda_profile(native, assets, mode, PARAMETERS)
    offset, fields = 0, []
    for name, width in STATE_FIELDS:
        fields.append({'field': name, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    result['observation_fields']['policy_state'].update(
        dimension=54, fields_in_order=fields,
        poses='world xyz metres plus quaternion wxyz; position differences in world frame',
        field_notes=dict(STATE_FIELD_NOTES))
    result['state_fields_scope'] = 'privileged native get_state_dict; policy uses only native 54D state'
    result['task_id'] = 'PokeCube-v1'
    result['native_success_definition'] = NATIVE_SUCCESS
    result['official_demonstration_commit'] = MODES[mode]['official_demonstration_commit']
    if mode == 'pd_joint_delta_pos':
        result['command_fields']['environment_action'].update(
            units=['raw_normalized_policy_input'] * 8,
            policy_output='deterministic official actor_mean submitted unchanged to native env.step',
            declared_native_box=[-1, 1], raw_actor_output_may_exceed_declared_box=True,
            recording_clipping=False,
            arm_mapping='measured qpos + 0.1 * native clip(command,-1,1) radians; use_target=False',
            gripper_mapping='absolute finger target = 0.015 + 0.025 * native clip(command,-1,1) metres; finger2 mimics finger1')
    return result


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='PokeCube-v1', robot_id='panda', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official PokeCube PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official PokeCube PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_poke_native_assets'], mode)
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='PokeCube-v1',
        label='PokeCube', runtime_paths=_runtime_paths, ik=mode != 'pd_joint_delta_pos')
    policy = load_policy(assets, torch)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = PpoTrajectory(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='PokeCube-v1', robot_id='panda', mode=mode, horizon=HORIZON)
            native = env.unwrapped
            if mode == 'pd_joint_delta_pos':
                validate_joint(native, assets)
            else:
                validate_ee(native, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            policy_rollout(recording, obs, policy, torch, buffer,
                policy_state=policy_state, command=lambda action: raw_command(action, mode))
            quality = dict(native_success=True, native_success_definition=NATIVE_SUCCESS,
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], metadata_sha256=assets['metadata']['sha256'],
                checkpoint_revision=REVISION, official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
                policy_loading='unchanged official v3.0.1 layer_init+Agent AST; strict tensor-only checkpoint load',
                robot_id='panda', control_mode=mode, sim_backend='physx_cuda', policy_observation_mode='state',
                policy_state_dimension=54, action_dimension=MODES[mode]['action_dimension'],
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
    with installed_assets_only(download_asset, 'PokeCube'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
