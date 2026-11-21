import copy
from contextlib import contextmanager
import sys
from pathlib import Path
import time
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import catalog, provider_registry, source_replay
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory
from local_platform.generation.native import CandidateStop
from local_platform.generation.source_replay_pusht_pos import runtime, source


def episode_fixture(tmp_path, steps=3):
    fixed = source.definition()
    # Values outside the nominal Box are deliberate official source commands.
    actions = (np.arange(steps * 3, dtype=np.float32).reshape(steps, 3) - 5) / np.float32(3)
    with h5py.File(tmp_path / 'trajectory.h5', 'w') as data:
        group = data.create_group('traj_50')
        group.create_dataset('actions', data=actions)
        for key, width in fixed['state_layout'].items():
            values = np.arange((steps + 1) * width, dtype=np.float32).reshape(steps + 1, width) / 100
            if key == 'articulations/panda_stick':
                # Preserve source GPU rounding of the PandaStick root.
                values[0, :7] = [-.61499786, 0, 6.668e-7, 1, 0, 0, 0]
            group.create_dataset('env_states/' + key, data=values)
    identity = {'directory': str(tmp_path), 'source': fixed}
    episode = {'key': 'traj_50', 'steps': steps, 'seed': 12345, 'source_success': True}
    return identity, episode, actions


@pytest.mark.parametrize('mutation', ['action_width', 'action_dtype', 'nonfinite_action', 'missing_state',
                                     'state_width', 'state_length', 'nonfinite_late_state', 'linked_episode', 'invented_task_state'])
def test_loader_rejects_incomplete_or_nonfinite_source_before_native(tmp_path, mutation):
    fixed, episode, _ = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        group = data['traj_50']
        if mutation in {'action_width', 'action_dtype'}:
            del group['actions']
            group.create_dataset('actions', data=np.zeros((3, 6 if mutation == 'action_width' else 3),
                                                          np.float64 if mutation == 'action_dtype' else np.float32))
        elif mutation == 'nonfinite_action':
            group['actions'][1, 0] = np.nan
        elif mutation == 'nonfinite_late_state':
            group['env_states/actors/Tee'][-1, 2] = np.inf
        elif mutation == 'invented_task_state':
            group.create_dataset('env_states/world_to_goal_trans', data=np.zeros((4, 1), np.float32))
        elif mutation == 'linked_episode':
            data.move('traj_50', 'original')
            data['traj_50'] = h5py.SoftLink('/original')
        else:
            del group['env_states/articulations/panda_stick']
            if mutation != 'missing_state':
                shape = (3, 27) if mutation == 'state_length' else (4, 26)
                group.create_dataset('env_states/articulations/panda_stick', data=np.zeros(shape, np.float32))
    with pytest.raises(ValueError):
        source.load_episode(fixed, episode)


class ReplayEnv:
    def __init__(self, initial, success_at=2, end=None, changed_restore=False):
        self.unwrapped = self
        self.state = copy.deepcopy(initial)
        self.success_at, self.end, self.changed_restore = success_at, end, changed_restore
        self.steps, self.restores, self.resets, self.commands = 0, [], [], []
        self.control_timestep = .05
        for name, value in runtime.TASK_CONSTANTS.items():
            setattr(self, name, value)
        for name, shape in runtime.TASK_ARRAY_SHAPES.items():
            setattr(self, name, np.zeros(shape, np.float32))
        self.goal_offset = np.array([-.156, -.1], np.float32)
        self.ee_starting_pos2D = np.array([-.321, .284, .001], np.float32)
        self.ee_starting_pos3D = np.array([-.321, .284, .024], np.float32)
        self.center_of_mass = (0, .0375)

    def reset(self, *, seed):
        self.resets.append(seed)
        self.steps = 0
        return self.get_obs(), {}

    def set_state_dict(self, value):
        self.restores.append(copy.deepcopy(value))
        self.state = copy.deepcopy(value)
        if self.changed_restore:
            self.state['actors']['Tee'][0, 0] += .01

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
    frame = {'obs__rgb_base_camera': np.full((4, 4, 3), obs['step'], np.uint8),
             'obs__qpos': np.full(7, obs['step'], np.float32),
             'obs__qvel': np.full(7, obs['step'], np.float32)}
    frame.update({'state__' + category + '_' + key: value[0].copy()
                  for category, values in env.get_state_dict().items() for key, value in values.items()})
    return frame


def buffer(max_steps=100):
    return ManiSkillTrajectory(max_steps, 10**7, time.monotonic() + 60)



@pytest.mark.parametrize('final_success', [True, False])
def test_generation_binds_controller_after_restore_and_releases_it(tmp_path, monkeypatch, final_success):
    fixed, episode, actions = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions) if final_success else 1)
    binding, solver = object(), object()
    events = []

    @contextmanager
    def bound(native, actual, torch, impl):
        assert native is env and actual is binding and impl is solver
        assert len(env.restores) == 1 and not env.commands
        events.append('bound')
        try:
            yield
        finally:
            events.append('released')

    def generate(spec, directory, emit, *, run_episode, **kwargs):
        return run_episode(env, actions, initial, episode, buffer())

    def record_frame(native_env, obs):
        assert events == ['bound']
        return capture(native_env, obs)

    original = runtime.run_episode
    monkeypatch.setattr(runtime, 'run_episode', lambda *args, **kwargs: original(*args, capture=record_frame, **kwargs))
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace())
    monkeypatch.setattr(runtime, 'load_compute_ik', lambda actual, torch: solver if actual is binding else None)
    monkeypatch.setattr(runtime, 'bind_position_ik', bound)
    monkeypatch.setattr(runtime.replay_runtime, 'generate', generate)
    spec = {'execution': {'pusht_pos_replay_assets': {'position_controller': binding}}}
    if final_success:
        runtime.generate(spec, tmp_path, None)
    else:
        with pytest.raises(CandidateStop, match='source_actions_exhausted_without_native_success'):
            runtime.generate(spec, tmp_path, None)
    assert events == ['bound', 'released']
    assert len(env.commands) == len(actions)


def test_request_cannot_extend_native_horizon(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((110, 3), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 100 and len(env.restores) == 1


def test_metadata_binds_historical_collection_and_preserves_finite_index():
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index + 8, 'episode_seed': 100 + index, 'elapsed_steps': 100,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(888)]
    episodes = source.metadata_index(metadata, fixed)
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == 'traj_50'
    assert len({source_replay.selected_episode(spec, index)['key'] for index in range(888)}) == 888
    with pytest.raises(ValueError, match='cannot repeat'):
        source_replay.selected_episode(spec, 888)
    metadata['commit_info']['commit_id'] = 'different'
    with pytest.raises(ValueError, match='collection metadata'):
        source.metadata_index(metadata, fixed)


def test_position_mode_retains_conservative_archive_family_but_pins_distinct_data():
    position = source.definition()
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PushT-v1')
    episodes = [{'key': 'traj_50'}]
    def spec(value):
        return {'execution': {'official_source': {'source': value, 'episodes': episodes}}, 'request': {'seed': 0}}
    assert source.RECIPE_ID != 'maniskill.PushT-v1.source_replay.v1'
    assert source_replay.source_family(spec(position), 0) == source_replay.source_family(spec(ee), 0)
    other = spec(position)
    other['execution']['official_source']['episodes'] = [{'key': 'traj_45'}]
    assert source_replay.source_family(spec(position), 0) != source_replay.source_family(other, 0)
    assert position['files']['trajectory.h5']['sha256'] != ee['files']['trajectory.h5']['sha256']
    assert position['sha256'] == position['archive']['sha256'] == ee['sha256']


def test_catalog_routes_new_mode_without_changing_existing_replay(monkeypatch):
    from local_platform.generation.source_replay_pusht_pos import assets
    from local_platform.generation import source_replay_maniskill_layouts
    from local_platform.runners import maniskill
    calls = []
    def position_source(*args, **kwargs):
        calls.append(args[0])
        return {'source': source.definition(), 'episodes': [{}] * 888}
    monkeypatch.setattr(source, 'source_identity', position_source)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, fresh: {'position_assets': fresh})
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': '',
        'maniskill_package_asset_root': '/fixed/assets', 'python': '/fixed/python', 'versions': {}})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    new = catalog.get_catalog(recipe_ids=[source.RECIPE_ID])['items'][0]
    assert new['release'] == '1.1.0' and 'baab60e' in new['description']
    assert new['provider'] == source.PROVIDER and new['control_mode'] == source.MODE
    assert new['name'] == 'PushT-v1 · 官方示范重放 · pd_ee_delta_pos'
    assert new['method'] == 'SOURCE_REPLAY' and new['source_episode_count'] == 888
    assert not new['available'] and new['validation_status'] == 'dependencies_checked'
    assert new['execution']['pusht_pos_replay_assets'] == {'position_assets': True}
    assert calls == [source.SOURCE_ID]
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PushT-v1')
    monkeypatch.setattr(source_replay, 'source_identity', lambda *args, **kwargs: {'source': ee, 'episodes': [{}]})
    monkeypatch.setattr(source_replay, 'physx_library_identity', lambda *args: {})
    monkeypatch.setattr(source_replay_maniskill_layouts, 'robot_asset_identity', lambda *args, **kwargs: {})
    old = catalog.get_catalog(recipe_ids=['maniskill.PushT-v1.source_replay.v1'])['items'][0]
    assert old['provider'] == 'maniskill_source_replay' and old['control_mode'] == 'pd_joint_delta_pos'
    assert old['name'] == 'PushT-v1 · 官方示范重放' and old['name'] != new['name']
    assert 'pusht_pos_replay_assets' not in old['execution']
    assert calls == [source.SOURCE_ID]


def test_new_provider_and_registry_do_not_enter_existing_execution_identities(monkeypatch):
    before = {provider: provider_registry.code_identity(provider) for provider in
              [path.stem for path in (provider_registry.ROOT / 'local_platform/generation/providers').glob('*.json')
               if path.stem != source.PROVIDER]}
    original = Path.read_bytes
    new_paths = {'config/generation/maniskill-pusht-pos-source.json',
                 'local_platform/generation/providers/' + source.PROVIDER + '.json',
                 'local_platform/generation/source_replay_pusht_pos/runtime.py'}
    def changed_bytes(path):
        value = original(path)
        if path.is_relative_to(provider_registry.ROOT) and path.relative_to(provider_registry.ROOT).as_posix() in new_paths:
            return value + b'isolated mutation'
        return value
    monkeypatch.setattr(Path, 'read_bytes', changed_bytes)
    assert before == {provider: provider_registry.code_identity(provider) for provider in before}


@pytest.mark.parametrize('values, out_of_range', [([.8, .8, .2], 0), ([1.5, -2, .7], 1)])
def test_position_commands_are_not_projected_clipped_scaled_or_padded(tmp_path, values, out_of_range):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    raw = np.array([values], np.float32)
    assert np.linalg.norm(raw[0]) > 1
    env = ReplayEnv(initial, success_at=1)
    arrays, result = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    recorded = arrays['command__environment_action']
    assert recorded.shape == (1, 3)
    assert env.commands[0].tobytes() == recorded[0].tobytes() == raw[0].tobytes()
    assert result['out_of_range_transitions'] == out_of_range
    assert 'rotation_radial_projection_transitions' not in result


def native_controller_fixture(monkeypatch=None):
    urdf = '/fixed/panda_stick.urdf'
    arm = type('PDEEPosController', (), {})()
    arm.config = type('PDEEPosControllerConfig', (SimpleNamespace,), {})(joint_names=[f'panda_joint{i}' for i in range(1, 8)],
        frame='root_translation', use_delta=True, use_target=False,
        interpolate=False, normalize_action=True, root_link_name=None, ee_link='panda_hand_tcp',
        drive_mode='force', pos_lower=-.1, pos_upper=.1,
        stiffness=1000, damping=100, force_limit=100, friction=0,
        delta_solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0}, urdf_path=urdf)
    arm.kinematics = SimpleNamespace(use_gpu_ik=True)
    control = SimpleNamespace(controllers={'arm': arm}, action_mapping={'arm': (0, 3)})
    agent = SimpleNamespace(uid='panda_stick', control_mode='pd_ee_delta_pos', arm_joint_names=arm.config.joint_names,
        urdf_path=urdf, controller=control, ee_link_name='panda_hand_tcp',
        robot=SimpleNamespace(get_active_joints=lambda: [SimpleNamespace(name=key) for key in arm.config.joint_names]))
    native = SimpleNamespace(agent=agent, control_mode='pd_ee_delta_pos', obs_mode='rgb', gpu_sim_enabled=True,
        num_envs=1, control_freq=20, sim_freq=100,
        single_action_space=SimpleNamespace(shape=(3,), dtype=np.float32, low=-np.ones(3), high=np.ones(3)))
    # Exact class identity now comes from the shared guard; these are synthetic native types.
    native.single_action_space.dtype = np.float32
    native.agent.ee_link_name = 'panda_hand_tcp'
    for controller in control.controllers.values():
        for name, value in {'stiffness': 1000, 'damping': 100, 'force_limit': 100, 'friction': 0}.items():
            if not hasattr(controller.config, name):
                setattr(controller.config, name, value)
    if monkeypatch is not None:
        types = (type(arm), type(arm.config),
                 type(control.controllers['gripper']) if 'gripper' in control.controllers else None,
                 type(control.controllers['gripper'].config) if 'gripper' in control.controllers else None)
        monkeypatch.setattr(runtime, 'native_controller_types', lambda: types)
    return native, {'robot': {'urdf_path': urdf}}


@pytest.mark.parametrize('mutation', ['translation_scale', 'config_class', 'frame', 'use_target', 'gpu_ik', 'solver',
                                     'controller_class', 'action_order', 'added_gripper', 'ik_urdf', 'damping', 'tcp'])
def test_native_guard_rejects_different_position_control_semantics(mutation, monkeypatch):
    native, assets = native_controller_fixture(monkeypatch)
    runtime.validate_native(native, assets)
    arm = native.agent.controller.controllers['arm']
    if mutation == 'translation_scale':
        arm.config.pos_upper = .2
    elif mutation == 'config_class':
        arm.config.__class__ = type('PDEEPoseControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'frame':
        arm.config.frame = 'body_translation'
    elif mutation == 'use_target':
        arm.config.use_target = True
    elif mutation == 'gpu_ik':
        arm.kinematics.use_gpu_ik = False
    elif mutation == 'solver':
        arm.config.delta_solver_config = {'type': 'pseudo_inverse', 'alpha': 1.0}
    elif mutation == 'controller_class':
        arm.__class__ = type('PDEEPoseController', (), {})
    elif mutation == 'action_order':
        native.agent.controller.action_mapping = {'arm': (1, 4)}
    elif mutation == 'added_gripper':
        native.agent.controller.controllers['gripper'] = SimpleNamespace()
    elif mutation == 'damping':
        arm.config.damping = 10
    elif mutation == 'tcp':
        native.agent.ee_link_name = 'panda_hand'
    else:
        arm.config.urdf_path = '/fixed/different.urdf'
    with pytest.raises(ValueError):
        runtime.validate_native(native, assets)


def test_profile_describes_native_position_mapping_and_pusht_boundaries():
    native = SimpleNamespace(control_freq=20, sim_freq=100)
    profile = runtime.profile(native, {'ik_dependencies': {'pytorch-kinematics': {'version': '0.7.6'}}})
    command = profile['command_fields']['environment_action']
    assert command['order'] == ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z']
    assert len(command['units']) == 3 and not command['recording_clipping'] and not command['action_conversion']
    assert not command['gripper']
    assert command['frame'] == 'root_translation' and 'rotation_mapping' not in command
    assert 'translational Jacobian pseudoinverse' in command['ik']
    assert 'three scaled translation deltas' in command['orientation_handling']
    assert runtime.PROFILE['runtime']['provenance']['position_controller_revision'] == (
        source.definition()['source_metadata_binding']['commit_info']['commit_id'])
    assert 'policy_state' not in profile['observation_fields']
    assert len(profile['observation_fields']['qpos']['joint_order']) == 7
    assert profile['state_fields_layout']['articulations/panda_stick'] == 27
    assert 'without repair or geometric acceptance' in profile['task_extra_state_policy']
    assert profile['native_success_definition'].endswith('pseudo_render_intersection() >= 0.90 only')
    assert 'native horizon 100' in profile['end_condition']


@pytest.mark.parametrize('tcp_offset, accepted', [('0 0 0.15', True), ('0 0 0.1034', False)])
def test_robot_assets_require_pandastick_tcp_instead_of_standard_panda(tmp_path, tcp_offset, accepted):
    from local_platform.generation.source_replay_pusht_pos import assets
    root = tmp_path / 'assets/robots/panda'
    root.mkdir(parents=True)
    arm = ''.join(f'<joint name="panda_joint{i}" type="revolute"/>' for i in range(1, 8))
    urdf = root / 'panda_stick.urdf'
    urdf.write_text('<robot name="panda_stick">' + arm +
        '<joint name="panda_hand_tcp_joint" type="fixed">' +
        f'<origin rpy="0 0 0" xyz="{tcp_offset}"/>' +
        '<parent link="panda_hand"/><child link="panda_hand_tcp"/></joint></robot>')
    if accepted:
        identity = assets.robot_asset_identity(tmp_path, fresh=True)
        assert identity['robot_uid'] == 'panda_stick'
        assert identity['urdf_path'] == str(urdf)
    else:
        with pytest.raises(ValueError, match='official PandaStick TCP offset'):
            assets.robot_asset_identity(tmp_path, fresh=True)

# Task-specific inputs used by the parametrized family contracts.
__all__ = ['CandidateStop', 'ReplayEnv', 'SimpleNamespace', 'buffer', 'capture', 'episode_fixture', 'h5py', 'np', 'runtime', 'source']
