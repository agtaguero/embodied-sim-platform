"""Two fixed official LiftPegUpright PPO policies using native 32D state."""
from __future__ import annotations

import importlib.metadata

from ..maniskill_shared import ppo_recording
from ..maniskill_shared.common import _runtime_paths, observation_frame
from ..maniskill_shared.ppo_panda import panda_profile, validate_ee, validate_joint
from ..maniskill_shared.ppo_recording import RawPolicyRecordingEnv
from ..maniskill_shared.ppo_runtime import installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import EpisodeBuffer, generation_loop
from .assets import MODES, PARAMETERS, REVISION, verify_assets
from .policy import load_policy

PROVIDER = 'maniskill_official_ppo_lift'
HORIZON = PARAMETERS['horizon']
NATIVE_SUCCESS = ('ManiSkill LiftPegUpright evaluate/info.success: '
    'abs(abs(matrix_to_euler_angles(quaternion_to_matrix(peg.q), "XYZ")[:, 2]) - pi/2) < 0.08 '
    'and abs(peg.z - 0.12) < 0.005; no static or grasp predicate')
STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]
STATE_FIELD_NOTES = {'extra.obj_pose': 'self.peg.pose.raw_pose'}


def policy_state(obs):
    return ppo_recording.policy_state(obs, 32, 'LiftPegUpright')


def raw_command(action, mode):
    return ppo_recording.raw_command(action, mode, MODES, 'LiftPegUpright')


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
        dimension=32, fields_in_order=fields,
        poses='world xyz metres plus quaternion wxyz',
        field_notes=dict(STATE_FIELD_NOTES))
    result['state_fields_scope'] = 'privileged native get_state_dict; policy uses only native 32D state'
    result['task_id'] = 'LiftPegUpright-v1'
    result['native_success_definition'] = NATIVE_SUCCESS
    result['end_condition'] = ('first native success with complete terminal frame; '
                               'otherwise native horizon 50 or request budget')
    result['official_evaluation_difference'] = ('platform stops at first native success; '
        'official script evaluates 50 steps with ignore_terminations')
    result['native_initialization'] = ('unchanged native reset(seed), TableSceneBuilder initialization; '
        'robot root [-0.615, 0, 0]; peg xy uniform [-0.1, 0.1], z=0.025; '
        'transforms3d.euler.euler2quat(pi/2, 0, 0)')
    result['native_reward'] = ('unchanged normalized_dense reward: alignment + lifting + reaching/5, '
        'success sets dense reward to 3, normalized by 3')
    result['official_success_docstring_note'] = ('official docstring describes a y-axis rotation; '
        'the unchanged executable evaluate uses Euler XYZ component index 2')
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
    fixed = dict(task_id='LiftPegUpright-v1', robot_id='panda', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official LiftPegUpright PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official LiftPegUpright PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_lift_native_assets'], mode)
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='LiftPegUpright-v1',
        label='LiftPegUpright', runtime_paths=_runtime_paths, initialization=True, ik=mode != 'pd_joint_delta_pos')
    policy = load_policy(assets, torch)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='LiftPegUpright-v1', robot_id='panda', mode=mode, horizon=HORIZON)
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
                policy_state_dimension=32, action_dimension=MODES[mode]['action_dimension'],
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='performed only by the unmodified official native controller',
                horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return buffer.finish(), profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    with installed_assets_only(download_asset, 'LiftPegUpright'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
