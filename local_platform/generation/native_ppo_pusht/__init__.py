"""Three fixed official PushT PPO policies using native PandaStick 31D state."""
from __future__ import annotations

import importlib.metadata
from contextlib import nullcontext

from ..maniskill_shared import ppo_recording
from ..maniskill_shared.common import _runtime_paths, observation_frame
from ..maniskill_shared.ppo_recording import RawPolicyRecordingEnv
from ..maniskill_shared.ppo_runtime import installed_assets_only, make_environment, policy_rollout, prepare_runtime
from ..native import EpisodeBuffer, generation_loop
from .assets import MODES, PARAMETERS, REVISION, verify_assets
from .historical_ik import REVISION as CONTROLLER_REVISION
from .historical_ik import bind_position_ik, load_compute_ik
from .policy import load_policy
from .validation import ARM_JOINTS, validate_native

PROVIDER = 'maniskill_official_ppo_pusht'
HORIZON = PARAMETERS['horizon']
NATIVE_SUCCESS = ('ManiSkill PushT evaluate/info.success: pseudo_render_intersection() >= 0.90; '
    'official 64x64 pixel intersection / goal area, not IoU; no EE return, static or grasp predicate')
STATE_FIELDS = [tuple(field) for field in PARAMETERS['state_fields']]
STATE_FIELD_NOTES = {'extra.tcp_pose': 'agent.tcp.pose.raw_pose',
                     'extra.goal_pos': 'goal_tee.pose.p', 'extra.obj_pose': 'tee.pose.raw_pose'}


def policy_state(obs):
    return ppo_recording.policy_state(obs, 31, 'PushT')


def raw_command(action, mode):
    return ppo_recording.raw_command(action, mode, MODES, 'PushT')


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
    gym, torch, download_asset = prepare_runtime(execution, assets, task_id='PushT-v1',
        label='PushT', runtime_paths=_runtime_paths, initialization=True, ik=mode != 'pd_joint_delta_pos')
    policy = load_policy(assets, torch)
    historical_ik = (load_compute_ik(assets['position_controller'], torch)
                     if mode == 'pd_ee_delta_pos' else None)

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = make_environment(gym, task_id='PushT-v1', robot_id='panda_stick', mode=mode, horizon=HORIZON)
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
                policy_rollout(recording, obs, policy, torch, buffer,
                    policy_state=policy_state, command=lambda action: raw_command(action, mode))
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
    with installed_assets_only(download_asset, 'PushT'):
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
