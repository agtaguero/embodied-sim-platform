import copy
from pathlib import Path
import time
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import catalog, provider_registry, source_replay
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory
from local_platform.generation.native import CandidateStop
from local_platform.generation.source_replay_pushcube_pos import runtime, source


def episode_fixture(tmp_path, steps=3):
    fixed = source.definition()
    # Values outside the nominal Box are deliberate official source commands.
    actions = (np.arange(steps * 4, dtype=np.float32).reshape(steps, 4) - 5) / np.float32(3)
    with h5py.File(tmp_path / 'trajectory.h5', 'w') as data:
        group = data.create_group('traj_42')
        group.create_dataset('actions', data=actions)
        for key, width in fixed['state_layout'].items():
            values = np.arange((steps + 1) * width, dtype=np.float32).reshape(steps + 1, width) / 100
            group.create_dataset('env_states/' + key, data=values)
    identity = {'directory': str(tmp_path), 'source': fixed}
    episode = {'key': 'traj_42', 'steps': steps, 'seed': 1738360773, 'source_success': True}
    return identity, episode, actions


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
    return ManiSkillTrajectory(max_steps, 10**7, time.monotonic() + 60)


def test_metadata_binds_historical_collection_and_preserves_finite_index():
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index, 'episode_seed': 100 + index, 'elapsed_steps': 50,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(1024) if index not in {52, 54, 114}]
    episodes = source.metadata_index(metadata, fixed)
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == 'traj_42'
    expected_ids = [*range(42, 52), 53, *range(55, 64)]
    assert [source_replay.selected_episode(spec, index)['key'] for index in range(20)] == [
        f'traj_{episode_id}' for episode_id in expected_ids]
    assert len({source_replay.selected_episode(spec, index)['key'] for index in range(1021)}) == 1021
    with pytest.raises(ValueError, match='cannot repeat'):
        source_replay.selected_episode(spec, 1021)
    metadata['commit_info']['commit_id'] = 'different'
    with pytest.raises(ValueError, match='collection metadata'):
        source.metadata_index(metadata, fixed)


def test_source_identity_keeps_sparse_pushcube_source_and_conservative_family():
    from local_platform.generation.source_replay_pullcube_pos import source as pull_source
    position = source.definition()
    other_task = pull_source.definition()
    assert position['sha256'] == position['archive']['sha256'] != other_task['archive']['sha256']
    assert position['files']['trajectory.h5']['sha256'] == '8b1f6f41b2d9a539efd98a1d7daaa9fd5dca322302f04b555ffe0107a752f312'
    assert position['files']['trajectory.json']['sha256'] == '23a3308629477ba86a9c3f29fc8dc47c1ac5d610a8550e046ada50ba17d090e5'
    assert position['episode_count'] == 1021 and position['source_metadata_binding']['env_info']['env_kwargs']['num_envs'] == 1024
    assert position['control_mode'] == 'pd_ee_delta_pos'
    assert position['state_layout'] == {'actors/cube': 13, 'actors/goal_region': 13,
        'actors/table-workspace': 13, 'articulations/panda': 31}
    assert source.registry()['native_sources']['envs/tasks/tabletop/push_cube.py'] == '8ae1536c13fae2fe8f5c84be0c60ff40a6acd625e738dfafc056ec333a16e0d8'
    assert 'envs/tasks/tabletop/pull_cube.py' not in source.registry()['native_sources']
    def spec(value, key='traj_42'):
        return {'execution': {'official_source': {'source': value, 'episodes': [{'key': key}]}},
                'request': {'seed': 0}}
    # Family grouping conservatively excludes controller identity; this local
    # alternate-mode fixture does not register another mode or claim equal motion.
    mode_variant = dict(position, control_mode='pd_ee_delta_pose', id='unregistered-mode-fixture')
    assert source_replay.source_family(spec(position), 0) == source_replay.source_family(spec(mode_variant), 0)
    assert source_replay.source_family(spec(position), 0) != source_replay.source_family(spec(position, 'traj_43'), 0)
    assert source_replay.source_family(spec(position), 0) != source_replay.source_family(spec(other_task), 0)


def test_catalog_routes_new_mode_without_changing_existing_replay(monkeypatch):
    from local_platform.generation.source_replay_pushcube_pos import assets
    from local_platform.generation import source_replay_maniskill_layouts
    from local_platform.runners import maniskill
    calls = []
    def position_source(*args, **kwargs):
        calls.append(args[0])
        return {'source': source.definition(), 'episodes': [{}] * 1021}
    monkeypatch.setattr(source, 'source_identity', position_source)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, fresh: {'position_assets': fresh})
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': '',
        'maniskill_package_asset_root': '/fixed/assets', 'python': '/fixed/python', 'versions': {}})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    new = catalog.get_catalog(recipe_ids=[source.RECIPE_ID])['items'][0]
    assert new['provider'] == source.PROVIDER and new['control_mode'] == source.MODE
    assert new['name'] == 'PushCube-v1 · 官方示范重放 · pd_ee_delta_pos'
    assert new['method'] == 'SOURCE_REPLAY' and new['source_episode_count'] == 1021
    assert not new['available'] and new['validation_status'] == 'dependencies_checked'
    assert new['execution']['pushcube_pos_replay_assets'] == {'position_assets': True}
    assert calls == [source.SOURCE_ID]
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PokeCube-v1')
    monkeypatch.setattr(source_replay, 'source_identity', lambda *args, **kwargs: {'source': ee, 'episodes': [{}]})
    monkeypatch.setattr(source_replay, 'physx_library_identity', lambda *args: {})
    monkeypatch.setattr(source_replay_maniskill_layouts, 'robot_asset_identity', lambda *args, **kwargs: {})
    old = catalog.get_catalog(recipe_ids=['maniskill.PokeCube-v1.source_replay.v1'])['items'][0]
    assert old['provider'] == 'maniskill_source_replay' and old['control_mode'] == 'pd_ee_delta_pos'
    assert old['name'] == 'PokeCube-v1 · 官方示范重放' and old['name'] != new['name']
    assert 'pushcube_pos_replay_assets' not in old['execution']
    assert calls == [source.SOURCE_ID]


def test_new_provider_and_registry_do_not_enter_existing_execution_identities(monkeypatch):
    before = {provider: provider_registry.code_identity(provider) for provider in
              [path.stem for path in (provider_registry.ROOT / 'local_platform/generation/providers').glob('*.json')
               if path.stem != source.PROVIDER]}
    original = Path.read_bytes
    new_paths = {'config/generation/maniskill-pushcube-pos-source.json',
                 'local_platform/generation/providers/' + source.PROVIDER + '.json',
                 'local_platform/generation/source_replay_pushcube_pos/runtime.py'}
    def changed_bytes(path):
        value = original(path)
        if path.is_relative_to(provider_registry.ROOT) and path.relative_to(provider_registry.ROOT).as_posix() in new_paths:
            return value + b'isolated mutation'
        return value
    monkeypatch.setattr(Path, 'read_bytes', changed_bytes)
    assert before == {provider: provider_registry.code_identity(provider) for provider in before}


def native_controller_fixture(monkeypatch):
    urdf = '/fixed/panda_v2.urdf'
    arm_type = type('PDEEPosController', (SimpleNamespace,), {})
    arm_config_type = type('PDEEPosControllerConfig', (SimpleNamespace,), {})
    gripper_type = type('PDJointPosMimicController', (SimpleNamespace,), {})
    gripper_config_type = type('PDJointPosMimicControllerConfig', (SimpleNamespace,), {})
    monkeypatch.setattr(runtime, 'native_controller_types', lambda: (
        arm_type, arm_config_type, gripper_type, gripper_config_type))
    arm = arm_type()
    arm.config = arm_config_type(joint_names=[f'panda_joint{i}' for i in range(1, 8)],
        frame='root_translation', use_delta=True, use_target=False,
        interpolate=False, normalize_action=True, root_link_name=None, ee_link='panda_hand_tcp',
        drive_mode='force', pos_lower=-.1, pos_upper=.1,
        stiffness=1000, damping=100, force_limit=100, friction=0,
        delta_solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0}, urdf_path=urdf)
    arm.kinematics = SimpleNamespace(use_gpu_ik=True)
    fingers = ['panda_finger_joint1', 'panda_finger_joint2']
    gripper = gripper_type(
        config=gripper_config_type(joint_names=fingers, normalize_action=True,
        use_delta=False, use_target=False, interpolate=False, drive_mode='force', lower=-.01, upper=.04,
        stiffness=1000, damping=100, force_limit=100, friction=0,
        mimic={'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}), control_joint_indices=np.array([0]))
    control = SimpleNamespace(controllers={'arm': arm, 'gripper': gripper}, action_mapping={'arm': (0, 3), 'gripper': (3, 4)})
    agent = SimpleNamespace(uid='panda', control_mode='pd_ee_delta_pos', arm_joint_names=arm.config.joint_names,
        urdf_path=urdf, controller=control, ee_link_name='panda_hand_tcp',
        robot=SimpleNamespace(get_active_joints=lambda: [SimpleNamespace(name=key) for key in arm.config.joint_names + fingers]))
    native = SimpleNamespace(agent=agent, control_mode='pd_ee_delta_pos', obs_mode='rgb', gpu_sim_enabled=True,
        num_envs=1, control_freq=20, sim_freq=100,
        single_action_space=SimpleNamespace(shape=(4,), dtype=np.float32, low=-np.ones(4), high=np.ones(4)))
    return native, {'robot': {'urdf_path': urdf}}


@pytest.mark.parametrize('mutation', ['position_scale', 'frame', 'use_target', 'gpu_ik', 'solver',
                                     'controller_class', 'config_class', 'same_name_controller', 'same_name_config',
                                     'arm_absolute', 'interpolation', 'normalization', 'action_dtype',
                                     'same_name_gripper', 'same_name_gripper_config', 'action_order', 'gripper_delta', 'gripper_class',
                                     'gripper_config_class', 'ik_urdf', 'damping', 'tcp', 'robot', 'finger_order',
                                     'action_width', 'gripper_range', 'arm_only'])
def test_native_guard_rejects_different_position_or_gripper_control_semantics(monkeypatch, mutation):
    native, assets = native_controller_fixture(monkeypatch)
    runtime.validate_native(native, assets)
    arm = native.agent.controller.controllers['arm']
    if mutation == 'position_scale':
        arm.config.pos_lower = -.05
    elif mutation == 'frame':
        arm.config.frame = 'body_translation'
    elif mutation == 'use_target':
        arm.config.use_target = True
    elif mutation == 'gpu_ik':
        arm.kinematics.use_gpu_ik = False
    elif mutation == 'solver':
        arm.config.delta_solver_config = {'type': 'pseudo_inverse', 'alpha': 1.0}
    elif mutation in {'controller_class', 'same_name_controller'}:
        arm.__class__ = type('PDEEPosController' if mutation == 'same_name_controller' else 'PDEEPoseController', (SimpleNamespace,), {})
    elif mutation in {'config_class', 'same_name_config'}:
        arm.config.__class__ = type('PDEEPosControllerConfig' if mutation == 'same_name_config' else 'PDEEPoseControllerConfig', (SimpleNamespace,), {})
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
        native.agent.controller.action_mapping = {'gripper': (0, 1), 'arm': (1, 4)}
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


def test_profile_describes_position_ik_and_absolute_mimic_gripper_without_invented_rotation():
    native = SimpleNamespace(control_freq=20, sim_freq=100)
    profile = runtime.profile(native, {'runtime_dependencies': {'numpy': {'version': '1.26.4'}, 'pytorch-kinematics': {'version': '0.7.6'}}})
    command = profile['command_fields']['environment_action']
    assert command['order'] == ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z', 'gripper_mimic']
    assert len(command['units']) == 4 and not command['recording_clipping'] and not command['action_conversion']
    assert command['frame'] == 'root_translation'
    assert 'scale by +0.1 metres' in command['translation_mapping']
    assert '0.015 + 0.025 * native clip(command,-1,1)' in command['gripper_mapping']
    assert 'finger2 mimics finger1' in command['gripper_mapping']
    assert 'damping0.0001' in command['ik'] and 'use_target=False' in command['ik']
    assert 'zero angular delta internally' in command['orientation_handling']
    assert 'no adapter orientation target or guarantee of fixed physical orientation' in command['orientation_handling']
    assert 'rotation_mapping' not in command and 'rotation_execution' not in command
    assert 'policy_state' not in profile['observation_fields']
    assert len(profile['observation_fields']['qpos']['joint_order']) == 9
    assert profile['state_fields_layout']['articulations/panda'] == 31
    assert profile['native_success_definition'] == runtime.NATIVE_SUCCESS
    assert 'xy distance < 0.1 metres AND cube z < 0.025 metres' in profile['native_success_definition']
    assert profile['runtime_dependency_versions']['numpy'] == '1.26.4'
    assert 'XY + [0.2,0], z=0.001' in profile['task_state_policy']
    assert 'no controller history' in profile['task_state_policy']
    assert 'serialized actor' in profile['task_state_policy']
    assert 'native horizon 50' in profile['end_condition']


@pytest.mark.parametrize('tcp_offset, fingers, accepted', [
    ('0 0 0.1034', True, True), ('0 0 0.15', True, False), ('0 0 0.1034', False, False)])
def test_robot_assets_require_standard_panda_tcp_and_fingers(tmp_path, tcp_offset, fingers, accepted):
    from local_platform.generation.source_replay_pushcube_pos import assets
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


def test_source_binding_is_checked_fresh_and_cannot_change_after_freeze(monkeypatch):
    current = {'source': source.definition(), 'episodes': [{}] * 1021}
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
    spec['recipe']['control_mode'] = 'pd_ee_delta_pose'
    with pytest.raises(ValueError, match='Unregistered'):
        source.verify_source(spec)


def test_dependency_identity_pins_numpy_overlay_and_rejects_missing_overlay(tmp_path, monkeypatch):
    from local_platform.generation.source_replay_pushcube_pos import assets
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


# Task-specific inputs used by the parametrized family contracts.
__all__ = ['CandidateStop', 'ReplayEnv', 'buffer', 'capture', 'episode_fixture', 'h5py', 'np', 'runtime', 'source']
