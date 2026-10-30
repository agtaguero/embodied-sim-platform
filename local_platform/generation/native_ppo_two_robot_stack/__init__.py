"""Fixed official dual PandaWristCam PPO with native 76D state and raw action16."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from ..native_maniskill import RecordingEnv, _runtime_paths, observation_frame
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy
from .validation import ARM_JOINTS, FINGER_JOINTS, ROBOT_UIDS, AGENT_KEYS, CAMERAS, validate_native, recording_quality

PROVIDER = 'maniskill_official_ppo_two_robot_stack'
HORIZON = 100
NATIVE_SUCCESS = ('ManiSkill TwoRobotStackCube evaluate/info.success: '
    'norm((cubeA-cubeB).xy) <= norm(cube_half_size.xy) + 0.005 AND '
    'abs((cubeA-cubeB).z - 0.04) <= 0.005 AND norm((cubeB-goal_region).xy) < 0.06 AND '
    'NOT left_agent.is_grasping(cubeA) AND NOT right_agent.is_grasping(cubeB); no static condition')
STATE_FIELDS = [(f'agent.{key}.{field}', 9) for key in AGENT_KEYS for field in ('qpos', 'qvel')] + [
    ('extra.left_arm_tcp', 7), ('extra.right_arm_tcp', 7), ('extra.goal_region_pos', 3),
    ('extra.cubeA_pose', 7), ('extra.cubeB_pose', 7), ('extra.left_arm_tcp_to_cubeA_pos', 3),
    ('extra.right_arm_tcp_to_cubeB_pos', 3), ('extra.cubeA_to_cubeB_pos', 3)]
STATE_FIELD_NOTES = {
    'extra.left_arm_tcp_to_cubeA_pos': 'cubeA.pose.p - left_agent.tcp.pose.p',
    'extra.right_arm_tcp_to_cubeB_pos': 'cubeB.pose.p - right_agent.tcp.pose.p',
    'extra.cubeA_to_cubeB_pos': 'cubeB.pose.p - cubeA.pose.p',
}


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 76) or state.dtype != np.float32:
        raise ValueError('TwoRobotStackCube PPO requires native float32 state with shape (1, 76)')
    return state[0].copy()


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported TwoRobotStackCube PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('TwoRobotStackCube PPO requires finite float32 actor_mean of the bound dimension')
    return command[0].copy()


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


class RawPolicyRecordingEnv(RecordingEnv):
    """Record raw actor16 against the official wrapped Box, above native Dict."""
    def step(self, action):
        self.buffer.check()
        command = array(action)
        if (command.dtype != np.float32 or command.shape != (16,)
                or command.shape != tuple(self.env.single_action_space.shape)):
            raise ValueError('TwoRobotStackCube PPO raw command shape/dtype differs from its wrapped action space')
        obs, reward, terminated, truncated, info = self.env.step(command.copy())
        self.last_info = info
        self.success = bool(scalar(info.get('success', False)))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        self.buffer.append({'command__environment_action': command}, self.capture(self.env, obs),
            float(scalar(reward)), terminated or self.success, truncated and not self.success,
            round((self.buffer.steps + 1) * float(self.unwrapped.control_timestep) * 1_000_000_000))
        if self.success:
            raise CandidateStop('native_success', success=True)
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
        if self.buffer.steps >= self.buffer.max_steps:
            raise CandidateStop('step_budget')
        return obs, reward, terminated, truncated, info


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
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('TwoRobotStackCube PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    from mani_skill.utils.wrappers import flatten
    from mani_skill.utils.wrappers.flatten import FlattenActionSpaceWrapper
    import transforms3d
    from transforms3d import euler, quaternions
    if Path(flatten.__file__).resolve() != installed / 'utils/wrappers/flatten.py':
        raise ValueError('TwoRobotStackCube PPO imported action wrapper from a different source')
    initialization_root = Path(assets['initialization_dependencies']['transforms3d']['module_root'])
    for module, filename in [(transforms3d, '__init__.py'), (euler, 'euler.py'), (quaternions, 'quaternions.py')]:
        if Path(module.__file__).resolve() != initialization_root / filename:
            raise ValueError('TwoRobotStackCube PPO imported initialization dependency from a different source')
    _verify_native_task(task_metadata('TwoRobotStackCube-v1'), REGISTERED_ENVS['TwoRobotStackCube-v1'])
    if not torch.cuda.is_available():
        raise ValueError('TwoRobotStackCube PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed TwoRobotStackCube PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('TwoRobotStackCube-v1', robot_uids=ROBOT_UIDS, num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            env = FlattenActionSpaceWrapper(env)
            validate_native(env, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            try:
                while True:
                    buffer.check()
                    policy_state(obs)
                    with torch.no_grad():
                        action = policy.actor_mean(obs)
                    obs, _, _, _, _ = recording.step(raw_command(action, mode))
            except CandidateStop as exc:
                if not exc.success:
                    raise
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
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
