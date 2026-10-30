"""Three fixed official PokeCube PPO policies using native 54D state."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..native_maniskill import _runtime_paths, observation_frame
from ..native_ppo import (HORIZON, profile as joint_profile, validate_native as validate_joint)
from ..native_ppo_ee import (RawPolicyRecordingEnv, profile as ee_profile, validate_native as validate_ee)
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy

PROVIDER = 'maniskill_official_ppo_poke'
NATIVE_SUCCESS = ('ManiSkill PokeCube evaluate/info.success: cube-goal xy Euclidean distance '
                  '< native goal_radius=0.05 metres AND agent.is_static(0.2); '
                  'grasp/alignment are reward fields, not additional success conditions')
STATE_FIELDS = [('agent.qpos', 9), ('agent.qvel', 9), ('extra.tcp_pose', 7),
                ('extra.cube_pose', 7), ('extra.peg_pose', 7), ('extra.goal_pos', 3),
                ('extra.tcp_to_peg_pos', 3), ('extra.peg_to_cube_pos', 3),
                ('extra.cube_to_goal_pos', 3), ('extra.peghead_to_cube_pos', 3)]
STATE_FIELD_NOTES = {
    'extra.goal_pos': 'official self.peg.pose.p; this field contains the peg position',
    'extra.tcp_to_peg_pos': 'self.peg.pose.p - self.agent.tcp.pose.p',
    'extra.peg_to_cube_pos': 'self.cube.pose.p - self.peg.pose.p',
    'extra.cube_to_goal_pos': 'self.goal_region.pose.p - self.cube.pose.p',
    'extra.peghead_to_cube_pos': '(self.peg.pose.p + [0.12, 0, 0]) - self.cube.pose.p; '
        'official peg_head_pos uses the direct world offset, without rotation',
}


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 54) or state.dtype != np.float32:
        raise ValueError('PokeCube PPO requires native float32 state with shape (1, 54)')
    return state[0].copy()


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported PokeCube PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('PokeCube PPO requires finite float32 actor_mean of the bound dimension')
    return command[0].copy()


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    frame['obs__policy_state'] = state
    return frame


def profile(native, assets, mode):
    # Reuse physical recording/controller descriptions, replacing task-specific
    # state and publication fields in this fresh dictionary only.
    result = (joint_profile(native) if mode == 'pd_joint_delta_pos'
              else ee_profile(native, assets, mode))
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
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('PokeCube PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    if mode != 'pd_joint_delta_pos':
        import pytorch_kinematics as pk
        from lxml import etree
        deps = assets['ik_dependencies']
        if (Path(pk.__file__).resolve() != Path(deps['pytorch-kinematics']['module_root']) / '__init__.py'
                or Path(etree.__file__).resolve().parent != Path(deps['lxml']['module_root'])):
            raise ValueError('PokeCube PPO imported IK dependencies from a different installed source')
    _verify_native_task(task_metadata('PokeCube-v1'), REGISTERED_ENVS['PokeCube-v1'])
    if not torch.cuda.is_available():
        raise ValueError('PokeCube PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed PokeCube PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('PokeCube-v1', robot_uids='panda', num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            if mode == 'pd_joint_delta_pos':
                validate_joint(native, assets)
            else:
                validate_ee(native, assets, mode)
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
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return buffer.finish(), profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
