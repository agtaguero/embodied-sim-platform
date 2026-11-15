"""Fixed official dual PandaWristCam PPO with native 76D state and raw action16."""
from __future__ import annotations

import importlib.metadata

import numpy as np

from ..maniskill_shared import ppo_recording
from ..maniskill_shared.common import _runtime_paths, observation_frame
from ..maniskill_shared.ppo_runtime import installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import EpisodeBuffer, generation_loop, scalar
from .assets import MODES, PARAMETERS, REVISION, verify_assets
from .policy import load_policy
from .validation import AGENT_KEYS, ARM_JOINTS, CAMERAS, FINGER_JOINTS, ROBOT_UIDS, recording_quality, validate_native

PROVIDER = 'maniskill_official_ppo_two_robot_stack'
HORIZON = PARAMETERS['horizon']
NATIVE_SUCCESS = ('ManiSkill TwoRobotStackCube evaluate/info.success: '
    'norm((cubeA-cubeB).xy) <= norm(cube_half_size.xy) + 0.005 AND '
    'abs((cubeA-cubeB).z - 0.04) <= 0.005 AND norm((cubeB-goal_region).xy) < 0.06 AND '
    'NOT left_agent.is_grasping(cubeA) AND NOT right_agent.is_grasping(cubeB); no static condition')
STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]
STATE_FIELD_NOTES = {
    'extra.left_arm_tcp_to_cubeA_pos': 'cubeA.pose.p - left_agent.tcp.pose.p',
    'extra.right_arm_tcp_to_cubeB_pos': 'cubeB.pose.p - right_agent.tcp.pose.p',
    'extra.cubeA_to_cubeB_pos': 'cubeB.pose.p - cubeA.pose.p',
}


def policy_state(obs):
    return ppo_recording.policy_state(obs, 76, 'TwoRobotStackCube')


def raw_command(action, mode):
    return ppo_recording.raw_command(action, mode, MODES, 'TwoRobotStackCube')


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    for camera in CAMERAS:
        image = frame.get('obs__rgb_' + camera)
        if image is None or image.dtype != np.uint8 or image.shape != (128, 128, 3):
            raise ValueError('TwoRobotStackCube requires complete native 128x128 RGB from all three cameras')
    for index, key in enumerate(AGENT_KEYS):
        for field in ('qpos', 'qvel'):
            value = frame.get(f'obs__{key}_{field}')
            if value is None or value.dtype != np.float32 or value.shape != (9,):
                raise ValueError('TwoRobotStackCube requires complete float32 proprioception for both arms')
        value = frame.get(f'state__articulations_panda_wristcam-agent-{index}')
        if value is None or value.dtype != np.float32 or value.shape != (31,):
            raise ValueError('TwoRobotStackCube requires complete native state for both articulations')
    for name in ('cubeA', 'cubeB', 'goal_region'):
        value = frame.get('state__actors_' + name)
        if value is None or value.dtype != np.float32 or value.shape != (13,):
            raise ValueError('TwoRobotStackCube requires native state for both cubes and the goal region')
    frame['obs__policy_state'] = state
    return frame


class RawPolicyRecordingEnv(ppo_recording.RawPolicyRecordingEnv):
    dimension = 16
    label = 'TwoRobotStackCube'
    wrapped_action_space = True


def profile(native, assets, mode):
    offset, fields = 0, []
    for name, width in STATE_FIELDS:
        fields.append({'field': name, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    observations = {'policy_state': {'dimension': 76, 'dtype': 'float32', 'fields_in_order': fields,
        'ordering': 'native get_obs state flatten insertion order; no sorting or normalization',
        'poses': 'world xyz metres plus quaternion wxyz; position differences in world frame',
        'field_notes': dict(STATE_FIELD_NOTES), 'policy_input': True},
        'rgb_*': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255], 'policy_input': False}}
    for key in AGENT_KEYS:
        observations[key + '_qpos'] = {'joint_order': ARM_JOINTS + FINGER_JOINTS,
            'units': ['rad'] * 7 + ['m'] * 2, 'policy_input': False}
        observations[key + '_qvel'] = {'joint_order': ARM_JOINTS + FINGER_JOINTS,
            'units': ['rad/s'] * 7 + ['m/s'] * 2, 'policy_input': False}
    return dict(benchmark_id='maniskill', backend_id='sapien', task_id='TwoRobotStackCube-v1',
        robot_id=list(ROBOT_UIDS), agent_keys=list(AGENT_KEYS), control_mode=mode,
        control_frequency_hz=float(native.control_freq), physics_frequency_hz=float(native.sim_freq),
        observation_mode='state+recorded_rgb+proprioception', camera_resolution=[128, 128],
        camera_names=list(CAMERAS), camera_binding={'base_camera': 'native look_at eye[0.3,0,0.6] target[-0.1,0,0.1]',
            **{name: 'corresponding agent camera_link-mounted identity pose; fov pi/2, near0.01/far100' for name in CAMERAS[1:]}},
        observation_fields=observations, command_fields={'environment_action': {
            'dtype': 'float32', 'units': ['raw_normalized_policy_input'] * 16,
            'order': [key + '.' + joint for key in AGENT_KEYS for joint in ARM_JOINTS + ['gripper_mimic']],
            'agent_slices': {key: [i * 8, (i + 1) * 8] for i, key in enumerate(AGENT_KEYS)},
            'mode': 'raw official actor_mean submitted unchanged through official FlattenActionSpaceWrapper',
            'declared_native_box': [-1, 1], 'raw_actor_output_may_exceed_declared_box': True,
            'recording_clipping': False, 'native_normalize_action': True,
            'arm_mapping': 'each arm measured qpos + 0.1 * native clip(command,-1,1) radians; use_target=False',
            'gripper_mapping': 'each absolute finger target = 0.015 + 0.025 * native clip(command,-1,1) metres; finger2 mimics finger1',
            'applied_at': 'one native env.step per transition; exact requested raw command recorded'}},
        state_fields_scope='privileged native get_state_dict including cubeA, cubeB, goal_region and both articulations; policy uses only native 76D state',
        state_fields_layout={'actors_*': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_panda_wristcam-agent-*': '31 values each: root pose7/linear+angular velocity6/qpos9/qvel9'},
        native_success_definition=NATIVE_SUCCESS,
        native_initialization=('unchanged native reset(seed), TableSceneBuilder dual PandaWristCam branch: '
            'same sampled qpos for both arms [0,pi/8,0,-5pi/8,0,3pi/4,pi/4,.04,.04] plus native normal noise .02; '
            'fingers reset .04; roots[0,-.75,0]/[0,+.75,0], yaw+pi/2/-pi/2 from original transforms3d; '
            'preserve original unused zeros/rand calls; cubeA xy[-.05,.05]x[-.2,-.1], '
            'cubeB xy[-.05,.05]x[.1,.2], z.02 with independent random z rotations; '
            'goal x[-.05,.05], y=-.1, z=.001, quaternion euler2quat(0,pi/2,0)'),
        native_reward='unchanged native normalized_dense multi-stage reward divided by 10',
        end_condition='first native success with complete terminal frame; otherwise native horizon 100 or request budget',
        official_evaluation_difference='platform stops at first native success; official script evaluates 100 steps with ignore_terminations',
        official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
        initialization_dependency_versions={key: value['version'] for key, value in assets['initialization_dependencies'].items()},
        camera_compatibility='all three cameras are recorded from current 3.0.1; historical MultiAgent did not prefix wrist cameras',
        controller_compatibility='current 3.0.1 explicit finger2 mimic mapping preserves historical scalar gripper command semantics',
        compatibility_scope='fixed ManiSkill 3.0.1 rollout, not replication of historical 1024-environment evaluation')


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='TwoRobotStackCube-v1', robot_id=list(ROBOT_UIDS), method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official TwoRobotStackCube PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official TwoRobotStackCube PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_two_robot_stack_native_assets'], mode)
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='TwoRobotStackCube-v1',
        label='TwoRobotStackCube', runtime_paths=_runtime_paths, initialization=True, action_wrapper=True)
    from mani_skill.utils.wrappers.flatten import FlattenActionSpaceWrapper
    policy = load_policy(assets, torch)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='TwoRobotStackCube-v1', robot_id=ROBOT_UIDS, mode=mode, horizon=HORIZON)
            native = env.unwrapped
            env = FlattenActionSpaceWrapper(env)
            validate_native(env, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            policy_rollout(recording, obs, policy, torch, buffer,
                policy_state=policy_state, command=lambda action: raw_command(action, mode))
            arrays = buffer.finish()
            camera_quality = recording_quality(arrays, buffer.steps)
            quality = dict(native_success=True, native_success_definition=NATIVE_SUCCESS,
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False,
                native_success_info={key: bool(scalar(recording.last_info[key])) for key in
                    ('is_cubeA_grasped', 'is_cubeB_grasped', 'is_cubeA_on_cubeB', 'cubeB_placed', 'success')},
                cameras=camera_quality)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], metadata_sha256=assets['metadata']['sha256'],
                checkpoint_revision=REVISION, official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
                policy_loading='unchanged official v3.0.1 layer_init+Agent AST; strict tensor-only checkpoint load',
                robot_id=list(ROBOT_UIDS), camera_names=list(CAMERAS), control_mode=mode, sim_backend='physx_cuda', policy_observation_mode='state',
                policy_state_dimension=76, action_dimension=MODES[mode]['action_dimension'],
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='unmodified official FlattenActionSpaceWrapper, then original per-agent native controllers',
                action_wrapper='mani_skill.utils.wrappers.flatten.FlattenActionSpaceWrapper',
                agent_keys=list(AGENT_KEYS), horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return arrays, profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    with installed_assets_only(download_asset, 'TwoRobotStackCube'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
