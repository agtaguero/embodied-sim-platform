"""Fixed official ANYmalC reach PPO with unchanged native state35 and raw action12."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from ..native_maniskill import RecordingEnv, _runtime_paths, observation_frame
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy
from .validation import JOINTS, CAMERAS, validate_native, recording_quality

PROVIDER = 'maniskill_official_ppo_anymal_reach'
HORIZON = 200
NATIVE_SUCCESS = ('ManiSkill AnymalC-Reach evaluate/info.success: XY robot-to-goal distance < 0.35 m '
                  'AND NOT agent.is_fallen(); fallen means base net contact force norm > 1 N')
STATE_FIELDS = [('agent.qpos', 12), ('agent.qvel', 12), ('extra.root_linear_velocity', 3),
    ('extra.root_angular_velocity', 3), ('extra.reached_goal', 1), ('extra.goal_pos', 2), ('extra.robot_to_goal', 2)]
COMPATIBILITY = ('Fixed ManiSkill 3.0.1 with current SAPIEN 3.0.3; native state order is unchanged. '
    'Historical demonstration source pins SAPIEN 3.0.0.b1 with different GPU articulation-link velocity slices; '
    'no velocity swap or adapter is applied and historical policy metric/equivalence is not claimed.')


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 35) or state.dtype != np.float32:
        raise ValueError('AnymalC-Reach PPO requires native float32 state with shape (1, 35)')
    return state[0].copy()


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported AnymalC-Reach PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('AnymalC-Reach PPO requires finite float32 actor_mean with shape (1, 12)')
    return command[0].copy()


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    image = frame.get('obs__rgb_base_camera')
    if image is None or image.dtype != np.uint8 or image.shape != (128, 128, 3):
        raise ValueError('AnymalC-Reach requires complete native 128x128 base camera RGB')
    for key, width in [('obs__qpos', 12), ('obs__qvel', 12),
                       ('state__articulations_anymal_c', 37), ('state__actors_goal', 13)]:
        value = frame.get(key)
        if value is None or value.dtype != np.float32 or value.shape != (width,):
            raise ValueError('AnymalC-Reach requires complete native proprioception, root/articulation and goal state')
    frame['obs__policy_state'] = state
    return frame


class RawPolicyRecordingEnv(RecordingEnv):
    """Record the exact float32 actor output before the original body controller clips it."""
    def step(self, action):
        self.buffer.check()
        command = array(action)
        if (command.dtype != np.float32 or command.shape != (12,)
                or command.shape != tuple(self.unwrapped.single_action_space.shape)):
            raise ValueError('AnymalC-Reach PPO raw command shape/dtype differs from its native action space')
        obs, reward, terminated, truncated, info = self.env.step(command.copy())
        self.last_info = info
        self.success = bool(scalar(info.get('success', False)))
        if self.success and bool(scalar(info.get('fail', False))):
            raise ValueError('AnymalC-Reach native success and failure cannot both be true')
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
    active_names = [joint.name for joint in native.agent.robot.get_active_joints()]
    offset, fields = 0, []
    for name, width in STATE_FIELDS:
        item = {'field': name, 'offset_start': offset, 'offset_stop_exclusive': offset + width}
        if name in ('agent.qpos', 'agent.qvel'):
            item['joint_order'] = active_names
        fields.append(item)
        offset += width
    return dict(benchmark_id='maniskill', backend_id='sapien', task_id='AnymalC-Reach-v1', robot_id='anymal_c',
        control_mode=mode, control_frequency_hz=float(native.control_freq), physics_frequency_hz=float(native.sim_freq),
        observation_mode='state+recorded_rgb+proprioception', camera_resolution=[128, 128], camera_names=list(CAMERAS),
        camera_binding={'base_camera': 'native root link base mounted look_at eye[0.5,0,0.1] target[1,0,0]; fov pi/2 near0.01 far100'},
        observation_fields={
            'policy_state': {'dimension': 35, 'dtype': 'float32', 'fields_in_order': fields,
                'ordering': 'native get_obs state flatten insertion order; no sorting, normalization or velocity swap',
                'field_notes': {'extra.reached_goal': 'info.success (reached geometric goal AND not fallen)',
                    'extra.goal_pos': 'world XY metres', 'extra.robot_to_goal': 'goal.pose.p[:,:2] - robot.pose.p[:,:2]',
                    'extra.root_linear_velocity': 'unchanged native root_linear_velocity; world m/s',
                    'extra.root_angular_velocity': 'unchanged native root_angular_velocity; world rad/s'}, 'policy_input': True},
            'qpos': {'joint_order': active_names, 'units': ['rad'] * 12, 'policy_input': False},
            'qvel': {'joint_order': active_names, 'units': ['rad/s'] * 12, 'policy_input': False},
            'rgb_base_camera': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255], 'policy_input': False}},
        command_fields={'environment_action': {'dtype': 'float32', 'units': ['raw_normalized_policy_input'] * 12,
            'order': JOINTS, 'mode': 'raw official actor_mean submitted unchanged to native body controller',
            'declared_native_box': [-1, 1], 'raw_actor_output_may_exceed_declared_box': True,
            'recording_clipping': False, 'native_normalize_action': True,
            'mapping': 'measured qpos + 0.225 * native clip(command,-1,1) radians; use_delta=True/use_target=False',
            'stiffness': 80, 'damping': 2, 'force_limit': 100, 'balance_passive_force': False,
            'applied_at': 'one native env.step per transition; exact requested raw command recorded'}},
        state_fields_scope='privileged native get_state_dict including full floating-root articulation and goal actor',
        state_fields_layout={'actors_goal': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_anymal_c': '37 values: root pose7/linear+angular velocity6/qpos12/qvel12; qpos/qvel use recorded native active joint order'},
        native_success_definition=NATIVE_SUCCESS,
        native_initialization=('unchanged native reset(seed); standing root [0,0,.545] with identity quaternion; '
            'qpos [.03,-.03,.03,-.03,.4,.4,-.4,-.4,-.8,-.8,.8,.8]; preserve two sequential original torch.rand '
            'calls for goal x=rand-.5+2.5, y=rand*2-1, z=0; no warmup or initial state replacement'),
        native_robot_physics='floating root; disable self collision; original nonroot link gravity disabled; root gravity enabled',
        native_reward='unchanged native normalized_dense reward divided by 3',
        end_condition='first native success with complete terminal frame; native failure terminates rejected candidate; otherwise native horizon 200 or request budget',
        official_evaluation_difference='platform stops at first native success or failure; official evaluation uses ignore_terminations',
        official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
        initialization_dependency_versions={key: value['version'] for key, value in assets['initialization_dependencies'].items()},
        compatibility_scope=COMPATIBILITY)


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='AnymalC-Reach-v1', robot_id='anymal_c', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official AnymalC-Reach PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1' or importlib.metadata.version('sapien') != '3.0.3':
        raise ValueError('Official AnymalC-Reach PPO requires ManiSkill 3.0.1 / SAPIEN 3.0.3')
    assets = verify_assets(execution['ppo_anymal_reach_native_assets'], mode)
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('AnymalC-Reach PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    from sapien.wrapper import actor_builder, urdf_loader
    import transforms3d
    from transforms3d import euler, quaternions
    for module, filename in [(actor_builder, 'wrapper/actor_builder.py'), (urdf_loader, 'wrapper/urdf_loader.py')]:
        if Path(module.__file__).resolve() != Path(assets['sapien_package_root']) / filename:
            raise ValueError('AnymalC-Reach PPO imported SAPIEN asset loader from a different source')
    initialization_root = Path(assets['initialization_dependencies']['transforms3d']['module_root'])
    for module, filename in [(transforms3d, '__init__.py'), (euler, 'euler.py'), (quaternions, 'quaternions.py')]:
        if Path(module.__file__).resolve() != initialization_root / filename:
            raise ValueError('AnymalC-Reach PPO imported initialization dependency from a different source')
    _verify_native_task(task_metadata('AnymalC-Reach-v1'), REGISTERED_ENVS['AnymalC-Reach-v1'])
    if not torch.cuda.is_available():
        raise ValueError('AnymalC-Reach PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed AnymalC-Reach PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('AnymalC-Reach-v1', robot_uids='anymal_c', num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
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
            success_info = {key: bool(scalar(recording.last_info[key]))
                            for key in ('success', 'fail', 'reached_goal', 'is_fallen')}
            success_info['robot_to_goal_dist'] = float(scalar(recording.last_info['robot_to_goal_dist']))
            quality = dict(native_success=True, native_success_definition=NATIVE_SUCCESS,
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True,
                initial_state_success=False, native_success_info=success_info, cameras=camera_quality)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', sapien_version='3.0.3', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], metadata_sha256=assets['metadata']['sha256'],
                checkpoint_revision=REVISION, official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
                policy_loading='unchanged official v3.0.1 layer_init+Agent AST; strict tensor-only checkpoint load',
                robot_id='anymal_c', camera_names=list(CAMERAS), control_mode=mode, sim_backend='physx_cuda',
                policy_observation_mode='state', policy_state_dimension=35, action_dimension=12,
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='original native CombinedController.body PDJointPosController clipping and scaling',
                horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope=COMPATIBILITY)
            return arrays, profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
