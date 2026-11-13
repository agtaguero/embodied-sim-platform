"""Three fixed official PushT PPO policies using native PandaStick 31D state."""
from __future__ import annotations

import importlib.metadata
from contextlib import nullcontext
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..native_maniskill import _runtime_paths, observation_frame
from ..native_ppo_ee import RawPolicyRecordingEnv
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy
from .validation import ARM_JOINTS, validate_native
from .historical_ik import REVISION as CONTROLLER_REVISION, bind_position_ik, load_compute_ik

PROVIDER = 'maniskill_official_ppo_pusht'
HORIZON = 100
NATIVE_SUCCESS = ('ManiSkill PushT evaluate/info.success: pseudo_render_intersection() >= 0.90; '
    'official 64x64 pixel intersection / goal area, not IoU; no EE return, static or grasp predicate')
STATE_FIELDS = [('agent.qpos', 7), ('agent.qvel', 7), ('extra.tcp_pose', 7),
                ('extra.goal_pos', 3), ('extra.obj_pose', 7)]
STATE_FIELD_NOTES = {'extra.tcp_pose': 'agent.tcp.pose.raw_pose',
                     'extra.goal_pos': 'goal_tee.pose.p', 'extra.obj_pose': 'tee.pose.raw_pose'}


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 31) or state.dtype != np.float32:
        raise ValueError('PushT PPO requires native float32 state with shape (1, 31)')
    return state[0].copy()


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported PushT PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('PushT PPO requires finite float32 actor_mean of the bound dimension')
    return command[0].copy()


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    frame['obs__policy_state'] = state
    return frame


def profile(native, assets, mode):
    offset, fields = 0, []
    for field, width in STATE_FIELDS:
        fields.append({'field': field, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    command = dict(dtype='float32', units=['raw_normalized_policy_input'] * MODES[mode]['action_dimension'],
        mode='raw official actor_mean submitted unchanged to native env.step',
        declared_native_box=[-1, 1], raw_actor_output_may_exceed_declared_box=True,
        recording_clipping=False, native_normalize_action=True,
        applied_at='one native env.step per transition; recorded values are the exact requested raw action')
    if mode == 'pd_joint_delta_pos':
        command.update(joint_order=ARM_JOINTS,
            arm_mapping='measured qpos + 0.1 * native clip(command,-1,1) radians; use_target=False')
    else:
        order = ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z']
        if mode == 'pd_ee_delta_pose':
            order += ['delta_rotation_x', 'delta_rotation_y', 'delta_rotation_z']
        command.update(order=order, frame=MODES[mode]['frame'],
            translation_mapping='native componentwise clip to [-1,1], then scale by 0.1 metres',
            rotation_mapping=('native projects original vector r/max(1,L2norm(r)), then multiplies rot_lower=-0.1; config rot_lower=-0.1, rot_upper=0.1; no pre-projection'
                if mode == 'pd_ee_delta_pose' else 'three zero rotation deltas appended by native controller'),
            ik='official GPU Jacobian Levenberg-Marquardt delta solve, alpha1, damping0.0001, use_target=False')
        if mode == 'pd_ee_delta_pos':
            command.update(rotation_mapping='orientation unconstrained by the historical position-only Jacobian',
                ik='unchanged official baab60e GPU position-only 3D Jacobian pseudoinverse; use_target=False',
                controller_revision=CONTROLLER_REVISION)
    return dict(benchmark_id='maniskill', backend_id='sapien', task_id='PushT-v1', robot_id='panda_stick',
        control_mode=mode, control_frequency_hz=float(native.control_freq),
        physics_frequency_hz=float(native.sim_freq), observation_mode='state+recorded_rgb+proprioception',
        camera_resolution=[128, 128],
        observation_fields={'policy_state': {'dimension': 31, 'dtype': 'float32', 'fields_in_order': fields,
            'ordering': 'native get_obs state flatten insertion order; no sorting or normalization',
            'poses': 'world xyz metres plus quaternion wxyz', 'field_notes': dict(STATE_FIELD_NOTES),
            'policy_input': True},
            'rgb_*': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255], 'policy_input': False},
            'qpos': {'joint_order': ARM_JOINTS, 'units': ['rad'] * 7, 'policy_input': False},
            'qvel': {'joint_order': ARM_JOINTS, 'units': ['rad/s'] * 7, 'policy_input': False}},
        command_fields={'environment_action': command},
        state_fields_scope='privileged native get_state_dict; policy uses only native 31D state',
        state_fields_layout={'actors_*': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_*': 'world root pose/velocity, qpos and qvel in observation joint order'},
        native_success_definition=NATIVE_SUCCESS,
        native_initialization=('unchanged native reset(seed), WhiteTableSceneBuilder; robot root [-0.615,0,0]; '
            'qpos [0.662,0.212,0.086,-2.685,-0.115,2.898,1.673] plus normal noise 0.02; '
            'goal [-0.156,-0.1,0.001], yaw 5pi/3; T xy offset uniform [-0.1,0.1]x[-0.1,0.2], '
            'z0.021 and random z rotation; original transforms3d.euler.euler2quat for goal and EE marker'),
        native_reward='unchanged normalized_dense pose/reach reward; success sets dense reward to 3, normalized by 3',
        official_success_docstring_note='official prose mentions EE end-zone; executable evaluate uses only pixel coverage',
        end_condition='first native success with complete terminal frame; otherwise native horizon 100 or request budget',
        official_evaluation_difference='platform stops at first native success; official script evaluates 100 steps with ignore_terminations',
        official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
        ik_dependency_versions={name: value['version'] for name, value in assets['ik_dependencies'].items()},
        compatibility_scope=('ManiSkill3.0.1 task/physics/reset with explicitly bound official baab60e position IK; '
            'not a complete historical runtime or historical1024-env evaluation' if mode == 'pd_ee_delta_pos'
            else 'new rollout under fixed ManiSkill 3.0.1, not replication of historical 1024-environment evaluation'))


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='PushT-v1', robot_id='panda_stick', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official PushT PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official PushT PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_pusht_native_assets'], mode)
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('PushT PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    import transforms3d
    from transforms3d import euler, quaternions
    initialization_root = Path(assets['initialization_dependencies']['transforms3d']['module_root'])
    for module, filename in [(transforms3d, '__init__.py'), (euler, 'euler.py'), (quaternions, 'quaternions.py')]:
        if Path(module.__file__).resolve() != initialization_root / filename:
            raise ValueError('PushT PPO imported initialization dependency from a different source')
    if mode != 'pd_joint_delta_pos':
        import pytorch_kinematics as pk
        from lxml import etree
        deps = assets['ik_dependencies']
        if (Path(pk.__file__).resolve() != Path(deps['pytorch-kinematics']['module_root']) / '__init__.py'
                or Path(etree.__file__).resolve().parent != Path(deps['lxml']['module_root'])):
            raise ValueError('PushT PPO imported IK dependencies from a different installed source')
    _verify_native_task(task_metadata('PushT-v1'), REGISTERED_ENVS['PushT-v1'])
    if not torch.cuda.is_available():
        raise ValueError('PushT PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    historical_ik = (load_compute_ik(assets['position_controller'], torch)
                     if mode == 'pd_ee_delta_pos' else None)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed PushT PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('PushT-v1', robot_uids='panda_stick', num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            validate_native(native, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            # reset may rebuild the agent; bind only the actual instance used
            # for this rollout, after verifying the rebuilt native controller.
            validate_native(native, assets, mode)
            controller = (bind_position_ik(native, assets['position_controller'], torch, historical_ik)
                          if mode == 'pd_ee_delta_pos' else nullcontext())
            with controller:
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
                robot_id='panda_stick', control_mode=mode, sim_backend='physx_cuda', policy_observation_mode='state',
                policy_state_dimension=31, action_dimension=MODES[mode]['action_dimension'],
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='raw action clipping/scaling performed only by the official3.0.1 native controller',
                horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            if mode == 'pd_ee_delta_pos':
                provenance.update(position_controller=assets['position_controller'],
                    controller_binding='per-environment official historical position-only IK; no package or class patch',
                    compatibility_scope=profile(native, assets, mode)['compatibility_scope'])
            return buffer.finish(), profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
