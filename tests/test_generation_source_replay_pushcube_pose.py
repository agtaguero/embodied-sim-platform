import copy
from pathlib import Path
import time
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import catalog, provider_registry, source_replay
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.source_replay_pushcube_pose import runtime, source


def episode_fixture(tmp_path, steps=3):
    fixed = source.definition()
    # Values outside the nominal Box are deliberate official source commands.
    actions = (np.arange(steps * 7, dtype=np.float32).reshape(steps, 7) - 5) / np.float32(3)
    with h5py.File(tmp_path / 'trajectory.h5', 'w') as data:
        group = data.create_group('traj_42')
        group.create_dataset('actions', data=actions)
        for key, width in fixed['state_layout'].items():
            values = np.arange((steps + 1) * width, dtype=np.float32).reshape(steps + 1, width) / 100
            group.create_dataset('env_states/' + key, data=values)
    identity = {'directory': str(tmp_path), 'source': fixed}
    episode = {'key': 'traj_42', 'steps': steps, 'seed': 1738360773, 'source_success': True}
    return identity, episode, actions


def test_loader_preserves_raw_values_and_native_singleton_state_batch(tmp_path):
    fixed, episode, expected = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    assert actions.dtype == np.float32 and actions.tobytes() == expected.tobytes()
    assert np.any(np.abs(actions) > 1)
    assert {category + '/' + key: value.shape for category, values in initial.items()
            for key, value in values.items()} == {key: (1, width) for key, width in fixed['source']['state_layout'].items()}
    with h5py.File(tmp_path / 'trajectory.h5', 'r') as data:
        for category, values in initial.items():
            for key, value in values.items():
                assert value.tobytes() == data['traj_42/env_states/' + category + '/' + key][0:1].tobytes()


@pytest.mark.parametrize('mutation', ['action_width', 'action_dtype', 'nonfinite_action', 'missing_state',
                                     'state_width', 'state_length', 'nonfinite_late_state', 'linked_episode'])
def test_loader_rejects_incomplete_or_nonfinite_source_before_native(tmp_path, mutation):
    fixed, episode, _ = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        group = data['traj_42']
        if mutation in {'action_width', 'action_dtype'}:
            del group['actions']
            group.create_dataset('actions', data=np.zeros((3, 3 if mutation == 'action_width' else 7),
                                                          np.float64 if mutation == 'action_dtype' else np.float32))
        elif mutation == 'nonfinite_action':
            group['actions'][1, 0] = np.nan
        elif mutation == 'nonfinite_late_state':
            group['env_states/actors/goal_region'][-1, 2] = np.inf
        elif mutation == 'linked_episode':
            data.move('traj_42', 'original')
            data['traj_42'] = h5py.SoftLink('/original')
        else:
            del group['env_states/articulations/panda']
            if mutation != 'missing_state':
                shape = (3, 31) if mutation == 'state_length' else (4, 30)
                group.create_dataset('env_states/articulations/panda', data=np.zeros(shape, np.float32))
    with pytest.raises(ValueError):
        source.load_episode(fixed, episode)


class ReplayEnv:
    def __init__(self, initial, success_at=2, end=None, changed_restore=False):
        self.unwrapped = self
        self.state = copy.deepcopy(initial)
        self.success_at, self.end, self.changed_restore = success_at, end, changed_restore
        self.steps, self.restores, self.resets, self.commands = 0, [], [], []
        self.control_timestep = .05

    def reset(self, *, seed):
        self.resets.append(seed)
        self.steps = 0
        # Native singleton reset may produce a different goal from historical GPU data.
        self.state['actors']['goal_region'][0, :3] += np.array([.31, -.12, .07], np.float32)
        return self.get_obs(), {}

    def set_state_dict(self, value):
        self.restores.append(copy.deepcopy(value))
        self.state = copy.deepcopy(value)
        if self.changed_restore:
            self.state['actors']['cube'][0, 0] += .01

    def get_state_dict(self):
        return self.state

    def get_obs(self):
        return {'step': self.steps}

    def evaluate(self):
        return {'success': self.success_at == 0}

    def step(self, command):
        self.commands.append(command.copy())
        command[:] = 99  # Recording must retain submitted values even if a backend mutates its input.
        self.steps += 1
        return self.get_obs(), .25, self.end == 'terminated', self.end == 'truncated', {'success': self.steps == self.success_at}


def capture(env, obs):
    return {'obs__rgb_base_camera': np.full((4, 4, 3), obs['step'], np.uint8),
            'obs__qpos': np.full(9, obs['step'], np.float32),
            **{'state__' + category + '_' + key: value[0].copy()
               for category, values in env.state.items() for key, value in values.items()}}


def buffer(max_steps=50):
    return EpisodeBuffer(max_steps, 10**7, time.monotonic() + 60)


def test_replay_restores_once_submits_exact_prefix_and_retains_terminal_observation(tmp_path):
    fixed, episode, expected = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial)
    arrays, result = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert env.resets == [episode['seed']] and len(env.restores) == 1
    assert np.asarray(env.commands).tobytes() == expected[:2].tobytes()
    assert arrays['command__environment_action'].tobytes() == expected[:2].tobytes()
    assert actions.tobytes() == expected.tobytes()
    assert arrays['obs__qpos'].shape == (3, 9)
    assert arrays['state__articulations_panda'].shape == (3, 31)
    assert arrays['obs__rgb_base_camera'][:, 0, 0, 0].tolist() == [0, 1, 2]
    assert arrays['terminated'].tolist() == [False, True]
    assert arrays['truncated'].tolist() == [False, False]
    assert arrays['sim_time_ns'].tolist() == [0, 50000000, 100000000]
    assert result['initial_state_max_abs_error'] == 0
    assert {key: value.shape for key, value in arrays.items() if key.startswith('state__')} == {
        'state__actors_cube': (3, 13), 'state__actors_goal_region': (3, 13),
        'state__actors_table-workspace': (3, 13), 'state__articulations_panda': (3, 31)}
    for category, values in initial.items():
        for key, value in values.items():
            assert env.restores[0][category][key].tobytes() == value.tobytes()
            assert arrays['state__' + category + '_' + key][0].tobytes() == value[0].tobytes()
    assert arrays['state__articulations_panda'][0, :7].tobytes() == initial['articulations']['panda'][0, :7].tobytes()


@pytest.mark.parametrize('kind, reason', [('initial', 'initial_state_success'),
    ('terminated', 'native_terminated'), ('truncated', 'native_horizon'),
    ('exhausted', 'source_actions_exhausted_without_native_success')])
def test_historical_source_success_cannot_override_current_native_failure(tmp_path, kind, reason):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=0 if kind == 'initial' else None, end=kind)
    with pytest.raises(CandidateStop, match=reason):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1
    assert len(env.commands) == (0 if kind == 'initial' else 3 if kind == 'exhausted' else 1)


def test_incompatible_restore_is_execution_error_without_a_recovery_attempt(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, changed_restore=True)
    with pytest.raises(ValueError, match='initial state differs'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and not env.commands


def test_request_cannot_extend_native_horizon(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((60, 7), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 50 and len(env.restores) == 1


def test_provider_stops_after_first_execution_error_and_emits_actual_rejection(tmp_path):
    attempted, events = [], []
    spec = {'recipe': {'task_id': 'PushCube-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10,
            'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024**3}}
    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for kind, fields in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


def test_metadata_binds_historical_collection_and_preserves_finite_index():
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index, 'episode_seed': 100 + index, 'elapsed_steps': 50,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(1024) if index not in {52, 94, 187, 342, 469, 652}]
    episodes = source.metadata_index(metadata, fixed)
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == 'traj_42'
    assert [source_replay.selected_episode(spec, index)['key'] for index in range(20)] == [
        f'traj_{index}' for index in [*range(42, 52), *range(53, 63)]]
    assert episodes[51]['key'] == 'traj_51' and episodes[52]['key'] == 'traj_53'
    assert source_replay.selected_episode(spec, 10)['key'] == 'traj_53'
    assert set(range(1024)) - {int(item['key'][5:]) for item in episodes} == {52, 94, 187, 342, 469, 652}
    assert len({source_replay.selected_episode(spec, index)['key'] for index in range(1018)}) == 1018
    with pytest.raises(ValueError, match='cannot repeat'):
        source_replay.selected_episode(spec, 1018)
    metadata['commit_info']['commit_id'] = 'different'
    with pytest.raises(ValueError, match='collection metadata'):
        source.metadata_index(metadata, fixed)


def test_source_identity_keeps_task_episode_archive_family_separate_from_exact_mode():
    from local_platform.generation.source_replay_pushcube_pos import source as position_source
    pose = source.definition()
    position = position_source.definition()
    assert pose['sha256'] == pose['archive']['sha256'] == position['archive']['sha256']
    assert pose['files']['trajectory.h5']['sha256'] == '9975ca1094f9c3ceaf04ac8c7975130cb25bcd5666370355cbf187cd54bae098'
    assert pose['files']['trajectory.h5']['sha256'] != position['files']['trajectory.h5']['sha256']
    assert pose['files']['trajectory.json']['sha256'] == 'fc2f096918612188e34720848681dfd50d8fc82b332fb98875d1659d0d17cfe9'
    assert pose['source_metadata_binding']['env_info']['env_kwargs']['num_envs'] == 1024
    assert source.registry()['native_sources']['envs/tasks/tabletop/push_cube.py'] == '8ae1536c13fae2fe8f5c84be0c60ff40a6acd625e738dfafc056ec333a16e0d8'
    assert 'envs/tasks/tabletop/pull_cube.py' not in source.registry()['native_sources']
    assert pose['id'] != position['id'] and pose['recipe_id'] != position['recipe_id']
    assert pose['episode_count'] == 1018 and pose['control_mode'] == 'pd_ee_delta_pose'
    assert pose['state_layout'] == {'actors/cube': 13, 'actors/goal_region': 13,
        'actors/table-workspace': 13, 'articulations/panda': 31}
    def spec(value, key='traj_42'):
        return {'execution': {'official_source': {'source': value, 'episodes': [{'key': key}]}},
                'request': {'seed': 0}}
    # Exact modes differ, while same archive/task/episode-key shares only the
    # conservative leakage family; this does not assert trajectory equality.
    assert source_replay.source_family(spec(pose), 0) == source_replay.source_family(spec(position), 0)
    assert source_replay.source_family(spec(pose), 0) != source_replay.source_family(spec(pose, 'traj_43'), 0)
    other_task = dict(pose, task_id='different-task')
    assert source_replay.source_family(spec(pose), 0) != source_replay.source_family(spec(other_task), 0)


def test_catalog_routes_new_mode_without_changing_existing_replay(monkeypatch):
    from local_platform.generation.source_replay_pushcube_pose import assets
    from local_platform.generation import source_replay_maniskill_layouts
    from local_platform.runners import maniskill
    calls = []
    def pose_source(*args, **kwargs):
        calls.append(args[0])
        return {'source': source.definition(), 'episodes': [{}] * 1018}
    monkeypatch.setattr(source, 'source_identity', pose_source)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, fresh: {'pose_assets': fresh})
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': '',
        'maniskill_package_asset_root': '/fixed/assets', 'python': '/fixed/python', 'versions': {}})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    new = catalog.get_catalog(recipe_ids=[source.RECIPE_ID])['items'][0]
    assert new['provider'] == source.PROVIDER and new['control_mode'] == source.MODE
    assert new['name'] == 'PushCube-v1 · 官方示范重放 · pd_ee_delta_pose'
    assert new['method'] == 'SOURCE_REPLAY' and new['source_episode_count'] == 1018
    assert not new['available'] and new['validation_status'] == 'dependencies_checked'
    assert new['execution']['pushcube_pose_replay_assets'] == {'pose_assets': True}
    assert calls == [source.SOURCE_ID]
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PokeCube-v1')
    monkeypatch.setattr(source_replay, 'source_identity', lambda *args, **kwargs: {'source': ee, 'episodes': [{}]})
    monkeypatch.setattr(source_replay, 'physx_library_identity', lambda *args: {})
    monkeypatch.setattr(source_replay_maniskill_layouts, 'robot_asset_identity', lambda *args, **kwargs: {})
    old = catalog.get_catalog(recipe_ids=['maniskill.PokeCube-v1.source_replay.v1'])['items'][0]
    assert old['provider'] == 'maniskill_source_replay' and old['control_mode'] == 'pd_ee_delta_pos'
    assert old['name'] == 'PokeCube-v1 · 官方示范重放' and old['name'] != new['name']
    assert 'pushcube_pose_replay_assets' not in old['execution']
    assert calls == [source.SOURCE_ID]


def test_new_provider_and_registry_do_not_enter_existing_execution_identities(monkeypatch):
    before = {provider: provider_registry.code_identity(provider) for provider in
              [path.stem for path in (provider_registry.ROOT / 'local_platform/generation/providers').glob('*.json')
               if path.stem != source.PROVIDER]}
    original = Path.read_bytes
    new_paths = {'config/generation/maniskill-pushcube-pose-source.json',
                 'local_platform/generation/providers/' + source.PROVIDER + '.json',
                 'local_platform/generation/source_replay_pushcube_pose/runtime.py'}
    def changed_bytes(path):
        value = original(path)
        if path.is_relative_to(provider_registry.ROOT) and path.relative_to(provider_registry.ROOT).as_posix() in new_paths:
            return value + b'isolated mutation'
        return value
    monkeypatch.setattr(Path, 'read_bytes', changed_bytes)
    assert before == {provider: provider_registry.code_identity(provider) for provider in before}


def test_rotation_inside_component_box_is_not_preprojected_by_adapter(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    # Each rotation coordinate is in [-1,1], but its L2 norm exceeds one. The
    # official controller must receive this original vector and project once.
    raw = np.array([[.2, -.3, .4, .8, .8, .2, .5]], np.float32)
    assert np.max(np.abs(raw[0])) < 1 and np.linalg.norm(raw[0, 3:6]) > 1
    env = ReplayEnv(initial, success_at=1)
    arrays, result = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    assert env.commands[0].tobytes() == arrays['command__environment_action'][0].tobytes() == raw[0].tobytes()
    assert result['rotation_radial_projection_transitions'] == result['out_of_range_transitions'] == 1


@pytest.mark.parametrize('width', [3, 4, 6, 8])
def test_loader_rejects_stick_position_and_joint_widths(tmp_path, width):
    fixed, episode, _ = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        del data['traj_42/actions']
        data['traj_42/actions'] = np.zeros((episode['steps'], width), np.float32)
    with pytest.raises(ValueError, match='float32 T x 7'):
        source.load_episode(fixed, episode)


def native_controller_fixture(monkeypatch):
    urdf = '/fixed/panda_v2.urdf'
    arm_type = type('PDEEPoseController', (SimpleNamespace,), {})
    arm_config_type = type('PDEEPoseControllerConfig', (SimpleNamespace,), {})
    gripper_type = type('PDJointPosMimicController', (SimpleNamespace,), {})
    gripper_config_type = type('PDJointPosMimicControllerConfig', (SimpleNamespace,), {})
    monkeypatch.setattr(runtime, 'native_controller_types', lambda: (
        arm_type, arm_config_type, gripper_type, gripper_config_type))
    arm = arm_type()
    arm.config = arm_config_type(joint_names=[f'panda_joint{i}' for i in range(1, 8)],
        frame='root_translation:root_aligned_body_rotation', use_delta=True, use_target=False,
        interpolate=False, normalize_action=True, root_link_name=None, ee_link='panda_hand_tcp',
        drive_mode='force', pos_lower=-.1, pos_upper=.1, rot_lower=-.1, rot_upper=.1,
        stiffness=1000, damping=100, force_limit=100, friction=0,
        delta_solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0}, urdf_path=urdf)
    arm.kinematics = SimpleNamespace(use_gpu_ik=True)
    fingers = ['panda_finger_joint1', 'panda_finger_joint2']
    gripper = gripper_type(
        config=gripper_config_type(joint_names=fingers, normalize_action=True,
        use_delta=False, use_target=False, interpolate=False, drive_mode='force', lower=-.01, upper=.04,
        stiffness=1000, damping=100, force_limit=100, friction=0,
        mimic={'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}), control_joint_indices=np.array([0]))
    control = SimpleNamespace(controllers={'arm': arm, 'gripper': gripper}, action_mapping={'arm': (0, 6), 'gripper': (6, 7)})
    agent = SimpleNamespace(uid='panda', control_mode='pd_ee_delta_pose', arm_joint_names=arm.config.joint_names,
        urdf_path=urdf, controller=control, ee_link_name='panda_hand_tcp',
        robot=SimpleNamespace(get_active_joints=lambda: [SimpleNamespace(name=key) for key in arm.config.joint_names + fingers]))
    native = SimpleNamespace(agent=agent, control_mode='pd_ee_delta_pose', obs_mode='rgb', gpu_sim_enabled=True,
        num_envs=1, control_freq=20, sim_freq=100,
        single_action_space=SimpleNamespace(shape=(7,), dtype=np.float32, low=-np.ones(7), high=np.ones(7)))
    return native, {'robot': {'urdf_path': urdf}}


@pytest.mark.parametrize('mutation', ['position_scale', 'rotation_sign', 'rotation_upper', 'solver_alpha', 'frame', 'use_target', 'gpu_ik', 'solver',
                                     'controller_class', 'config_class', 'same_name_controller', 'same_name_config',
                                     'arm_absolute', 'interpolation', 'normalization', 'action_dtype',
                                     'same_name_gripper', 'same_name_gripper_config', 'action_order', 'gripper_delta', 'gripper_class',
                                     'gripper_config_class', 'ik_urdf', 'damping', 'tcp', 'robot', 'finger_order',
                                     'action_width', 'gripper_range', 'arm_only'])
def test_native_guard_rejects_different_pose_or_gripper_control_semantics(monkeypatch, mutation):
    native, assets = native_controller_fixture(monkeypatch)
    runtime.validate_native(native, assets)
    arm = native.agent.controller.controllers['arm']
    if mutation == 'position_scale':
        arm.config.pos_lower = -.05
    elif mutation == 'rotation_sign':
        arm.config.rot_lower = .1
    elif mutation == 'rotation_upper':
        arm.config.rot_upper = .2
    elif mutation == 'solver_alpha':
        arm.config.delta_solver_config = {'type': 'levenberg_marquardt', 'alpha': .5}
    elif mutation == 'frame':
        arm.config.frame = 'body_translation'
    elif mutation == 'use_target':
        arm.config.use_target = True
    elif mutation == 'gpu_ik':
        arm.kinematics.use_gpu_ik = False
    elif mutation == 'solver':
        arm.config.delta_solver_config = {'type': 'pseudo_inverse', 'alpha': 1.0}
    elif mutation in {'controller_class', 'same_name_controller'}:
        arm.__class__ = type('PDEEPoseController' if mutation == 'same_name_controller' else 'PDEEPosController', (SimpleNamespace,), {})
    elif mutation in {'config_class', 'same_name_config'}:
        arm.config.__class__ = type('PDEEPoseControllerConfig' if mutation == 'same_name_config' else 'PDEEPosControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'same_name_gripper':
        native.agent.controller.controllers['gripper'].__class__ = type('PDJointPosMimicController', (SimpleNamespace,), {})
    elif mutation == 'same_name_gripper_config':
        native.agent.controller.controllers['gripper'].config.__class__ = type('PDJointPosMimicControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'arm_absolute':
        arm.config.use_delta = False
    elif mutation == 'interpolation':
        arm.config.interpolate = True
    elif mutation == 'normalization':
        arm.config.normalize_action = False
    elif mutation == 'action_dtype':
        native.single_action_space.dtype = np.float64
    elif mutation == 'action_order':
        native.agent.controller.action_mapping = {'gripper': (0, 1), 'arm': (1, 7)}
    elif mutation == 'gripper_delta':
        native.agent.controller.controllers['gripper'].config.use_delta = True
    elif mutation == 'gripper_class':
        native.agent.controller.controllers['gripper'].__class__ = type('PDJointPosController', (SimpleNamespace,), {})
    elif mutation == 'gripper_config_class':
        native.agent.controller.controllers['gripper'].config.__class__ = type('PDJointPosControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'action_width':
        native.single_action_space.shape = (3,)
    elif mutation == 'gripper_range':
        native.agent.controller.controllers['gripper'].config.lower = 0
    elif mutation == 'arm_only':
        native.agent.controller.controllers.pop('gripper')
    elif mutation == 'damping':
        arm.config.damping = 10
    elif mutation == 'tcp':
        native.agent.ee_link_name = 'panda_hand'
    elif mutation == 'robot':
        native.agent.uid = 'panda_stick'
    elif mutation == 'finger_order':
        native.agent.robot.get_active_joints = lambda: [SimpleNamespace(name=key) for key in runtime.ARM + list(reversed(runtime.FINGERS))]
    else:
        arm.config.urdf_path = '/fixed/different.urdf'
    with pytest.raises(ValueError):
        runtime.validate_native(native, assets)


def test_profile_describes_native_pose_mapping_without_policy_or_adapter_ik():
    native = SimpleNamespace(control_freq=20, sim_freq=100)
    profile = runtime.profile(native, {'runtime_dependencies': {'numpy': {'version': '1.26.4'}, 'pytorch-kinematics': {'version': '0.7.6'}}})
    command = profile['command_fields']['environment_action']
    assert command['order'] == ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z',
                                'delta_rotation_x', 'delta_rotation_y', 'delta_rotation_z', 'gripper_mimic']
    assert len(command['units']) == 7 and not command['recording_clipping'] and not command['action_conversion']
    assert 'rot_lower=-0.1' in command['rotation_mapping']
    assert 'damping0.0001' in command['ik'] and 'no adapter Euler/quaternion conversion' in command['rotation_execution']
    assert 'policy_state' not in profile['observation_fields']

    assert len(profile['observation_fields']['qpos']['joint_order']) == 9
    assert profile['state_fields_layout']['articulations/panda'] == 31
    assert profile['native_success_definition'] == runtime.NATIVE_SUCCESS
    assert 'xy distance < 0.1 metres AND cube z < 0.025 metres' in profile['native_success_definition']
    assert 'XY + [0.2,0], z=0.001' in profile['task_state_policy']
    assert 'no controller history' in profile['task_state_policy']
    assert profile['runtime_dependency_versions']['numpy'] == '1.26.4'
    assert 'no prior componentwise rotation clipping' in command['rotation_mapping']
    assert 'one solve at current measured qpos' in command['ik'] and 'no convergence guarantee' in command['ik']
    assert 'bypassing compute_target_pose' in command['rotation_execution']
    assert command['frame'] == 'root_translation:root_aligned_body_rotation'
    assert '0.015 + 0.025 * native clip(command,-1,1)' in command['gripper_mapping']
    assert 'serialized actor' in profile['task_state_policy']
    assert 'native horizon 50' in profile['end_condition']


@pytest.mark.parametrize('tcp_offset, fingers, accepted', [
    ('0 0 0.1034', True, True), ('0 0 0.15', True, False), ('0 0 0.1034', False, False)])
def test_robot_assets_require_standard_panda_tcp_and_fingers(tmp_path, tcp_offset, fingers, accepted):
    from local_platform.generation.source_replay_pushcube_pose import assets
    root = tmp_path / 'assets/robots/panda'
    root.mkdir(parents=True)
    joints = ''.join(f'<joint name="panda_joint{i}" type="revolute"/>' for i in range(1, 8))
    if fingers:
        joints += ''.join(f'<joint name="panda_finger_joint{i}" type="prismatic"/>' for i in (1, 2))
    urdf = root / 'panda_v2.urdf'
    urdf.write_text('<robot name="panda">' + joints +
        '<joint name="panda_hand_tcp_joint" type="fixed">' +
        f'<origin rpy="0 0 0" xyz="{tcp_offset}"/>' +
        '<parent link="panda_hand"/><child link="panda_hand_tcp"/></joint></robot>')
    if accepted:
        identity = assets.robot_asset_identity(tmp_path, fresh=True)
        assert identity['robot_uid'] == 'panda' and identity['urdf_path'] == str(urdf)
    else:
        with pytest.raises(ValueError):
            assets.robot_asset_identity(tmp_path, fresh=True)


@pytest.mark.parametrize('leaf', ['actors/goal_region', 'actors/table-workspace', 'articulations/panda'])
def test_initial_restore_must_preserve_goal_table_and_robot_without_repair(tmp_path, leaf):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    category, name = leaf.split('/')
    class CorruptRestoreEnv(ReplayEnv):
        def set_state_dict(self, value):
            super().set_state_dict(value)
            self.state[category][name][0, 0] += .01
    env = CorruptRestoreEnv(initial)
    with pytest.raises(ValueError, match='initial state differs'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and not env.commands
    assert env.state[category][name][0, 0] != initial[category][name][0, 0]


def test_native_success_on_horizon_retains_complete_terminal_observation(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=50)
    original_step = env.step
    def step(command):
        obs, reward, terminated, _, info = original_step(command)
        return obs, reward, terminated, env.steps == 50, info
    env.step = step
    arrays, _ = runtime.run_episode(env, np.zeros((50, 7), np.float32), initial, episode, buffer(), capture=capture)
    assert arrays['obs__qpos'].shape[0] == 51
    assert arrays['terminated'][-1] and not arrays['truncated'][-1]


def test_source_binding_is_checked_fresh_and_cannot_change_after_freeze(monkeypatch):
    current = {'source': source.definition(), 'episodes': [{}] * 1018}
    recipe = {'id': source.RECIPE_ID, 'provider': source.PROVIDER, 'method': 'SOURCE_REPLAY',
              'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'task_id': 'PushCube-v1',
              'robot_id': 'panda', 'control_mode': source.MODE, 'official_source_id': source.SOURCE_ID}
    spec = {'recipe': recipe, 'request': {'max_candidates': 20},
            'execution': {'runtime_root': '/fixed', 'official_source': copy.deepcopy(current)}}
    calls = []
    def identity(source_id, root, *, fresh=False):
        calls.append((source_id, root, fresh))
        return current
    monkeypatch.setattr(source, 'source_identity', identity)
    assert source.verify_source(spec) == current
    assert calls == [(source.SOURCE_ID, '/fixed', True)]
    spec['execution']['official_source']['source']['files']['trajectory.h5']['sha256'] = 'changed'
    with pytest.raises(ValueError, match='changed after plan freeze'):
        source.verify_source(spec)
    spec['execution']['official_source'] = copy.deepcopy(current)
    spec['recipe']['control_mode'] = 'pd_joint_delta_pos'
    with pytest.raises(ValueError, match='Unregistered'):
        source.verify_source(spec)


def test_dependency_identity_pins_numpy_overlay_and_rejects_missing_overlay(tmp_path, monkeypatch):
    from local_platform.generation.source_replay_pushcube_pose import assets
    monkeypatch.setattr(assets, 'DEPENDENCIES', {})
    monkeypatch.setattr(assets, 'DEPENDENCY_METADATA', {'numpy': 'numpy', 'torch': 'torch'})
    base = tmp_path / '.runtimes/envs/maniskill/lib/python3.12/site-packages'
    overlay = tmp_path / '.runtimes/envs/generation-maniskill/lib/python3.12/site-packages'
    def distribution(directory, name, version):
        metadata = Path(f'{name}-{version}.dist-info/METADATA')
        (directory / metadata).parent.mkdir(parents=True, exist_ok=True)
        (directory / metadata).write_text(f'Name: {name}\nVersion: {version}\n')
        (directory / name).mkdir(exist_ok=True)
        (directory / name / '__init__.py').write_text(f'__version__ = "{version}"\n')
        return SimpleNamespace(metadata={'Name': name}, version=version, files=[metadata],
                               locate_file=lambda name: directory / name)
    base_numpy = distribution(base, 'numpy', '2.5.4')
    base_torch = distribution(base, 'torch', '2.9.0')
    overlay_numpy = distribution(overlay, 'numpy', '1.26.4')
    installed = {str(base): [base_numpy, base_torch], str(overlay): [overlay_numpy]}
    monkeypatch.setattr(assets.importlib.metadata, 'distributions', lambda *, path: installed[path[0]])
    identity = assets.dependency_identity(base, tmp_path, fresh=True)
    assert identity['numpy']['version'] == '1.26.4'
    assert identity['numpy']['module_root'] == str(overlay / 'numpy')
    assert identity['torch']['module_root'] == str(base / 'torch')
    installed[str(overlay)] = []
    with pytest.raises(ValueError, match='runtime dependency is missing: numpy'):
        assets.dependency_identity(base, tmp_path, fresh=True)
    installed[str(overlay)] = [distribution(overlay, 'numpy', '2.5.4')]
    with pytest.raises(ValueError, match='requires the generation NumPy 1.26.4 overlay'):
        assets.dependency_identity(base, tmp_path, fresh=True)


def test_xy_alignment_does_not_override_native_cube_height_failure(tmp_path):
    fixed, episode, expected = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    class HeightEnv(ReplayEnv):
        def step(self, command):
            obs, reward, terminated, truncated, _ = super().step(command)
            cube = self.state['actors']['cube'][0]
            cube[:2] = self.state['actors']['goal_region'][0, :2]
            cube[2] = .03 if self.steps == 1 else .02
            # The current pinned native predicate supplies the result; adapter
            # must not substitute XY-only success or historical source labels.
            return obs, reward, terminated, truncated, {'success': bool(cube[2] < .025)}
    env = HeightEnv(initial)
    arrays, _ = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.commands) == 2
    assert arrays['command__environment_action'].tobytes() == expected[:2].tobytes()
    assert arrays['terminated'].tolist() == [False, True]
    assert arrays['state__actors_cube'][1, 2] > .025
    assert arrays['state__actors_cube'][2, 2] < .025


@pytest.mark.parametrize('leaf', ['actors/cube', 'actors/goal_region', 'actors/table-workspace', 'articulations/panda'])
def test_nonfinite_restored_state_stops_without_a_second_restore_or_step(tmp_path, leaf):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    category, key = leaf.split('/')
    class NonfiniteEnv(ReplayEnv):
        def set_state_dict(self, value):
            super().set_state_dict(value)
            self.state[category][key][0, 0] = np.nan
    env = NonfiniteEnv(initial)
    with pytest.raises(ValueError, match='nonfinite'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and not env.commands


def test_metadata_order_is_preserved_even_when_ids_are_not_sorted():
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    ids = list(reversed([index for index in range(1024) if index not in {52, 94, 187, 342, 469, 652}]))
    metadata['episodes'] = [{'episode_id': index, 'episode_seed': 100 + index, 'elapsed_steps': 25,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in ids]
    episodes = source.metadata_index(metadata, fixed)
    assert [item['key'] for item in episodes] == [f'traj_{index}' for index in ids]
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == f'traj_{ids[42]}'


@pytest.mark.parametrize('mutation', ['duplicate', 'bool_id', 'negative_seed', 'horizon', 'mode', 'reset', 'label'])
def test_metadata_rejects_ambiguous_or_incompatible_episode_binding(mutation):
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index, 'episode_seed': 100 + index, 'elapsed_steps': 25,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(1024) if index not in {52, 94, 187, 342, 469, 652}]
    first = metadata['episodes'][0]
    if mutation == 'duplicate':
        first['episode_id'] = metadata['episodes'][1]['episode_id']
    elif mutation == 'bool_id':
        first['episode_id'] = False
    elif mutation == 'negative_seed':
        first['episode_seed'] = -1
    elif mutation == 'horizon':
        first['elapsed_steps'] = 51
    elif mutation == 'mode':
        first['control_mode'] = 'pd_ee_delta_pos'
    elif mutation == 'reset':
        first['reset_kwargs'] = {'options': {'reconfigure': True}}
    else:
        first['success'] = 1
    with pytest.raises(ValueError):
        source.metadata_index(metadata, fixed)


@pytest.mark.parametrize('bad_value', [np.nan, np.inf, -np.inf])
def test_runtime_nonfinite_command_is_rejected_without_submitting_or_repairing(tmp_path, bad_value):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    actions[0, 6] = bad_value
    env = ReplayEnv(initial)
    with pytest.raises(ValueError, match='nonfinite'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and not env.commands


@pytest.mark.parametrize('raw, radial, normalized', [
    ([.2, -.3, .4, .2, .3, .1, .5], 0, 0),
    ([.2, -.3, .4, 2.5, -.3, 1.25, .5], 1, 1),
    ([2.5, -3, .4, 0, 0, 0, 2.25], 0, 1),
    ([.2, -.3, .4, .8, .8, .2, 2.25], 1, 1),
])
def test_pose_and_absolute_gripper_preserve_raw_commands_and_separate_radial_metric(tmp_path, raw, radial, normalized):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    raw = np.asarray([raw], np.float32)
    env = ReplayEnv(initial, success_at=1)
    arrays, result = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    assert env.commands[0].tobytes() == arrays['command__environment_action'][0].tobytes() == raw[0].tobytes()
    assert result['rotation_radial_projection_transitions'] == radial
    assert result['out_of_range_transitions'] == normalized
