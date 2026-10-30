"""Fixed official PickCube PPO EE policies with exact raw-action submission."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop, scalar
from ..native_maniskill import RecordingEnv, _runtime_paths
from ..native_ppo import (ARM_JOINTS, FINGER_JOINTS, HORIZON, capture, policy_state,
                         profile as state_policy_profile)
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy

PROVIDER = 'maniskill_official_ppo_ee'


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported EE PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('EE PPO requires finite native float32 actor_mean of the bound dimension')
    return command[0].copy()


class RawPolicyRecordingEnv(RecordingEnv):
    """Submit and record the exact actor output; native controllers preprocess it.

    Official PPO submits values outside the declared normalized Box. Rotation
    uses radial projection, so componentwise clipping changes direction. Even
    pre-projecting radially can be projected again after float32 roundoff. This
    provider alone accepts raw finite float32 commands; native bounds and the
    shared RecordingEnv are unchanged.
    """
    def step(self, action):
        self.buffer.check()
        command = array(action)
        if command.dtype != np.float32 or command.shape != tuple(self.unwrapped.single_action_space.shape):
            raise ValueError('EE PPO raw command shape/dtype differs from its controller')
        obs, reward, terminated, truncated, info = self.env.step(command.copy())
        self.last_info = info
        self.success = bool(scalar(info.get('success', False)))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        timestep = float(self.unwrapped.control_timestep)
        self.buffer.append({'command__environment_action': command}, self.capture(self.env, obs),
                           float(scalar(reward)), terminated or self.success, truncated and not self.success,
                           round((self.buffer.steps + 1) * timestep * 1_000_000_000))
        if self.success:
            raise CandidateStop('native_success', success=True)
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
        if self.buffer.steps >= self.buffer.max_steps:
            raise CandidateStop('step_budget')
        return obs, reward, terminated, truncated, info


def validate_native(native, assets, mode):
    fixed, agent = MODES[mode], native.agent
    if (agent.uid != 'panda' or native.control_mode != mode or native.obs_mode != 'state'
            or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM_JOINTS
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])):
        raise ValueError('EE PPO native robot, state or GPU binding differs')
    dimension = fixed['action_dimension']
    space = native.single_action_space
    if (tuple(space.shape) != (dimension,) or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('EE PPO native declared action bounds differ')
    controller = agent.controller
    if (list(controller.controllers) != ['arm', 'gripper'] or dict(controller.action_mapping)
            != {'arm': (0, dimension - 1), 'gripper': (dimension - 1, dimension)}):
        raise ValueError('EE PPO native controller action order differs')
    arm, gripper = controller.controllers['arm'], controller.controllers['gripper']
    config = arm.config
    if (type(arm).__name__ != fixed['controller_class'] or list(config.joint_names) != ARM_JOINTS
            or config.frame != fixed['frame'] or not config.use_delta or config.use_target
            or config.interpolate or not config.normalize_action or config.root_link_name is not None
            or config.ee_link != 'panda_hand_tcp' or config.drive_mode != 'force'
            or config.pos_lower != -.1 or config.pos_upper != .1
            or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
            or Path(config.urdf_path).resolve() != Path(assets['urdf_path'])
            or not arm.kinematics.use_gpu_ik):
        raise ValueError('EE PPO official EE frame, mapping or GPU IK differs')
    if mode == 'pd_ee_delta_pose' and (config.rot_lower != -.1 or config.rot_upper != .1):
        raise ValueError('EE PPO official rotation scale differs')
    config = gripper.config
    if (list(config.joint_names) != FINGER_JOINTS or not config.normalize_action
            or config.use_delta or config.use_target or config.interpolate
            or config.lower != -.01 or config.upper != .04
            or config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('EE PPO absolute mimic gripper mapping differs')


def profile(native, assets, mode):
    result = state_policy_profile(native)
    result['control_mode'] = mode
    result['official_demonstration_commit'] = MODES[mode]['official_demonstration_commit']
    order = ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z']
    if mode == 'pd_ee_delta_pose':
        order += ['delta_rotation_x', 'delta_rotation_y', 'delta_rotation_z']
    result['command_fields'] = {'environment_action': {
        'order': order + ['gripper_mimic'], 'dtype': 'float32',
        'units': ['raw_normalized_policy_input'] * MODES[mode]['action_dimension'],
        'mode': 'raw official actor_mean submitted unchanged to native env.step',
        'declared_native_box': [-1, 1], 'raw_actor_output_may_exceed_declared_box': True,
        'recording_clipping': False, 'native_normalize_action': True,
        'frame': MODES[mode]['frame'],
        'translation_mapping': 'native componentwise clip to [-1,1], then scale by 0.1 metres',
        'rotation_mapping': ('native projects original vector r/max(1,L2norm(r)), then multiplies rot_lower=-0.1; no pre-projection'
                             if mode == 'pd_ee_delta_pose' else 'three zero rotation deltas appended by native controller'),
        'gripper_mapping': 'native absolute finger target = 0.015 + 0.025*clip(g,-1,1) metres; finger2 mimics finger1',
        'ik': 'official GPU Jacobian Levenberg-Marquardt delta solve, alpha1, damping0.0001, use_target=False',
        'applied_at': 'one native env.step per transition; recorded values are the exact requested raw action'}}
    result['ik_dependency_versions'] = {name: value['version'] for name, value in assets['ik_dependencies'].items()}
    return result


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
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('EE PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    import pytorch_kinematics as pk
    from lxml import etree
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    deps = assets['ik_dependencies']
    if (Path(pk.__file__).resolve() != Path(deps['pytorch-kinematics']['module_root']) / '__init__.py'
            or Path(etree.__file__).resolve().parent != Path(deps['lxml']['module_root'])):
        raise ValueError('EE PPO imported IK dependencies from a different installed source')
    _verify_native_task(task_metadata('PickCube-v1'), REGISTERED_ENVS['PickCube-v1'])
    if not torch.cuda.is_available():
        raise ValueError('EE PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed EE PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('PickCube-v1', robot_uids='panda', num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            validate_native(native, assets, mode)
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
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return buffer.finish(), profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
