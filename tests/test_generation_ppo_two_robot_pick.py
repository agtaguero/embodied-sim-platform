"""Dual-arm PPO keeps official flattening, both robot states and three RGB streams."""
import ast
import builtins
from contextlib import nullcontext
from copy import deepcopy
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog, native_ppo_two_robot_pick as provider, provider_registry
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.native_ppo_two_robot_pick import assets, policy
from local_platform.generation.native_ppo_two_robot_pick.validation import (
    ARM_JOINTS, FINGER_JOINTS, AGENT_KEYS, CAMERAS, ROBOT_UIDS, validate_native, recording_quality)
from local_platform.generation.acceptance import admission_evidence_fields

MODE = 'pd_joint_delta_pos'


def box(dimension):
    return NS(shape=(dimension,), dtype=np.float32, low=-np.ones(dimension), high=np.ones(dimension))


def image(frame):
    rgb = np.full((1, 128, 128, 3), frame % 254, dtype=np.uint8)
    rgb[:, 0, 0] = 255
    return rgb


@pytest.fixture
def official_action():
    """Use the fixed publisher wrapper method, without importing/starting an engine."""
    runtime = Path(os.environ.get('SIM_PLATFORM_RUNTIME_ROOT', str(Path(__file__).resolve().parents[1])))
    paths = list((runtime / '.runtimes/envs/maniskill/lib').glob('python*/site-packages/mani_skill/utils/wrappers/flatten.py'))
    if len(paths) != 1:
        pytest.skip('Pinned ManiSkill source not installed; no native engine is required for this test')
    source = paths[0].read_bytes()
    assert hashlib.sha256(source).hexdigest() == assets.NATIVE_SHA256['utils/wrappers/flatten.py']
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)
               and node.name == 'FlattenActionSpaceWrapper')
    action = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'action')
    namespace = {'common': NS(batch=lambda value: np.expand_dims(value, 0))}
    exec(compile(ast.Module(body=[action], type_ignores=[]), str(paths[0]), 'exec'), namespace)
    return namespace['action']


def native_fixture(tmp_path):
    urdf = tmp_path / 'panda_v3.urdf'
    agents = []
    for index in range(2):
        common = dict(use_target=False, interpolate=False, normalize_action=True, drive_mode='force',
                      stiffness=1000, damping=100, force_limit=100, friction=0.)
        arm = type('PDJointPosController', (), {})()
        arm.config = NS(**common, joint_names=list(ARM_JOINTS), use_delta=True, lower=-.1, upper=.1)
        gripper = type('PDJointPosMimicController', (), {})()
        gripper.config = NS(**common, joint_names=list(FINGER_JOINTS), use_delta=False, lower=-.01, upper=.04,
                            mimic={'panda_finger_joint2': {'joint': 'panda_finger_joint1'}})
        gripper.control_joint_indices = np.array([0], dtype=np.int32)
        robot = NS(name=f'panda_wristcam-agent-{index}', links_map={'camera_link': object()},
                   get_active_joints=lambda: [NS(name=name) for name in ARM_JOINTS + FINGER_JOINTS])
        agents.append(NS(uid='panda_wristcam', control_mode=MODE, robot=robot, urdf_path=urdf,
            arm_joint_names=list(ARM_JOINTS), ee_link_name='panda_hand_tcp', single_action_space=box(8),
            controller=NS(controllers={'arm': arm, 'gripper': gripper}, action_mapping={'arm': (0, 7), 'gripper': (7, 8)})))
    modes = {key: MODE for key in AGENT_KEYS}
    agent = NS(agents=agents, agents_dict=dict(zip(AGENT_KEYS, agents)), control_mode=modes,
               _sensor_config_agent_map={CAMERAS[1]: 0, CAMERAS[2]: 1})
    configs = {}
    for i, name in enumerate(CAMERAS):
        configs[name] = NS(uid=name, width=128, height=128, fov=np.pi / 2, near=.01, far=100,
            intrinsic=None, shader_pack='minimal', entity_uid=None,
            mount=agents[i - 1].robot.links_map['camera_link'] if i else None,
            pose=NS(raw_pose=np.array([0, 0, 0, 1, 0, 0, 0], dtype=np.float32)))
    native = NS(robot_uids=ROBOT_UIDS, agent=agent, left_agent=agents[0], right_agent=agents[1],
        control_mode=modes, obs_mode='state', gpu_sim_enabled=True, num_envs=1, control_freq=20, sim_freq=100,
        single_action_space={key: box(8) for key in AGENT_KEYS}, _sensor_configs=configs,
        _sensors={name: NS(config=config) for name, config in configs.items()},
        _default_sensor_configs=[deepcopy(configs['base_camera'])])
    env = type('FlattenActionSpaceWrapper', (), {'__module__': 'mani_skill.utils.wrappers.flatten'})()
    env.unwrapped, env.base_env = native, native
    env.single_action_space = box(16)
    env._orig_single_action_space = deepcopy(native.single_action_space)
    return env, {'urdf_path': str(urdf), 'robot_uids': list(ROBOT_UIDS)}


@pytest.mark.parametrize('damage', [None, 'swap_agents', 'single_robot', 'mode_string', 'right_mode',
    'right_joint', 'right_target', 'right_force', 'right_mimic', 'right_mapping', 'right_box',
    'wrapped_box', 'wrapper_order', 'missing_camera', 'swap_wrist_mount', 'right_camera_pose'])
def test_native_binding_checks_both_arms_flatten_order_and_cameras(tmp_path, damage):
    env, binding = native_fixture(tmp_path)
    n = env.unwrapped
    right = n.agent.agents[1]
    if damage == 'swap_agents':
        n.agent.agents.reverse()
    elif damage == 'single_robot':
        n.robot_uids = ('panda_wristcam',)
    elif damage == 'mode_string':
        n.control_mode = MODE
    elif damage == 'right_mode':
        right.control_mode = 'pd_joint_pos'
    elif damage == 'right_joint':
        right.arm_joint_names[0] = 'foreign_joint'
    elif damage == 'right_target':
        right.controller.controllers['arm'].config.use_target = True
    elif damage == 'right_force':
        right.controller.controllers['gripper'].config.force_limit = 1000
    elif damage == 'right_mimic':
        right.controller.controllers['gripper'].config.mimic = {'panda_finger_joint1': {'joint': 'panda_finger_joint2'}}
    elif damage == 'right_mapping':
        right.controller.action_mapping = {'arm': (1, 8), 'gripper': (0, 1)}
    elif damage == 'right_box':
        n.single_action_space[AGENT_KEYS[1]].high[0] = 2
    elif damage == 'wrapped_box':
        env.single_action_space = box(8)
    elif damage == 'wrapper_order':
        env._orig_single_action_space = dict(reversed(list(env._orig_single_action_space.items())))
    elif damage == 'missing_camera':
        del n._sensors[CAMERAS[2]]
    elif damage == 'swap_wrist_mount':
        n._sensor_configs[CAMERAS[2]].mount = n.agent.agents[0].robot.links_map['camera_link']
    elif damage == 'right_camera_pose':
        n._sensor_configs[CAMERAS[2]].pose.raw_pose[0] = .1
    if damage:
        with pytest.raises(ValueError):
            validate_native(env, binding, MODE)
    else:
        validate_native(env, binding, MODE)


def recording_fixture(tmp_path, official_action, terminal=2):
    env, binding = native_fixture(tmp_path)
    native = env.unwrapped
    native.control_timestep, native.device, native.steps, native.closed = .05, 'fixture-device', 0, False
    native.observed = []
    native.unwrapped = native
    native.agent.get_proprioception = lambda: {
        key: {field: np.full((1, 9), index * 20 + native.steps + (10 if field == 'qvel' else 0), dtype=np.float32)
              for field in ('qpos', 'qvel')} for index, key in enumerate(AGENT_KEYS)}
    native._get_obs_sensor_data = lambda: {name: {'rgb': image(native.steps + i)} for i, name in enumerate(CAMERAS)}
    native.get_state_dict = lambda: {'articulations': {
        f'panda_wristcam-agent-{i}': np.full((1, 31), i + native.steps, dtype=np.float32) for i in range(2)},
        'actors': {'cube': np.full((1, 13), native.steps, dtype=np.float32), 'goal_site': np.ones((1, 13), dtype=np.float32)}}

    def reset(*, seed):
        assert seed == 42
        return np.arange(66, dtype=np.float32)[None], {'success': False}

    def step(command):
        native.observed.append(deepcopy(command))
        native.steps += 1
        return np.arange(66, dtype=np.float32)[None] + native.steps, .25, False, native.steps == terminal, {
            'success': native.steps == terminal, 'is_obj_placed': native.steps == terminal,
            'is_right_arm_static': native.steps == terminal, 'is_left_arm_static': False, 'is_grasped': False}

    native.reset, native.step = reset, step
    native.close = lambda: setattr(native, 'closed', True)
    env.reset, env.close = reset, native.close
    env.step = lambda command: native.step(official_action(env, command))
    return env, binding


def test_exact_original_flatten_mapping_and_complete_dual_terminal_state(tmp_path, official_action):
    env, _ = recording_fixture(tmp_path, official_action)
    raw = np.linspace(-4, 5, 16, dtype=np.float32)[None]
    buffer = EpisodeBuffer(100, 5000000, float('inf'))
    recording = provider.RawPolicyRecordingEnv(env, buffer, 42, capture=provider.capture)
    recording.reset(seed=42)
    recording.step(provider.raw_command(raw, MODE))
    with pytest.raises(CandidateStop) as stopped:
        recording.step(provider.raw_command(raw, MODE))
    assert stopped.value.success and stopped.value.reason == 'native_success'
    data = buffer.finish()
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 2, axis=0))
    for command in env.unwrapped.observed:
        assert list(command) == list(AGENT_KEYS)
        np.testing.assert_array_equal(command[AGENT_KEYS[0]], raw[:, :8])
        np.testing.assert_array_equal(command[AGENT_KEYS[1]], raw[:, 8:])
    assert data['obs__policy_state'].shape == (3, 66)
    np.testing.assert_array_equal(data['obs__policy_state'][-1], np.arange(66) + 2)
    for i, key in enumerate(AGENT_KEYS):
        assert data['obs__' + key + '_qpos'].shape == data['obs__' + key + '_qvel'].shape == (3, 9)
        assert data[f'state__articulations_panda_wristcam-agent-{i}'].shape == (3, 31)
    assert all(data['obs__rgb_' + name].shape == (3, 128, 128, 3) for name in CAMERAS)
    assert set(recording_quality(data, 2)) == set(CAMERAS)
    assert buffer.terminated == [False, True] and buffer.truncated == [False, False]
    with pytest.raises(CandidateStop, match='episode_already_completed'):
        recording.step(raw[0])
    assert len(env.unwrapped.observed) == 2


@pytest.mark.parametrize('camera', CAMERAS)
@pytest.mark.parametrize('damage', ['missing', 'short', 'uniform', 'unchanged'])
def test_each_camera_requires_complete_changing_nonuniform_rgb(camera, damage):
    arrays = {'obs__rgb_' + name: np.concatenate([image(0), image(1)]) for name in CAMERAS}
    key = 'obs__rgb_' + camera
    if damage == 'missing':
        del arrays[key]
    elif damage == 'short':
        arrays[key] = arrays[key][:1]
    elif damage == 'uniform':
        arrays[key][-1] = 1
    else:
        arrays[key][-1] = arrays[key][0]
    with pytest.raises((ValueError, KeyError)):
        recording_quality(arrays, 1)


def test_state66_raw16_and_profile_preserve_native_order():
    state = np.arange(66, dtype=np.float32)[None]
    actual = provider.policy_state(state)
    assert np.array_equal(actual, state[0]) and not np.shares_memory(actual, state)
    for bad in [np.zeros((1, 48), np.float32), state.astype(np.float64), state[0], np.full_like(state, np.inf)]:
        with pytest.raises(ValueError):
            provider.policy_state(bad)
    raw = np.linspace(-3, 4, 16, dtype=np.float32)[None]
    np.testing.assert_array_equal(provider.raw_command(raw, MODE), raw[0])
    for bad in [raw.astype(np.float64), raw[0], raw[:, :8], np.full_like(raw, np.nan)]:
        with pytest.raises(ValueError):
            provider.raw_command(bad, MODE)
    description = provider.profile(NS(control_freq=20, sim_freq=100), {'initialization_dependencies': {}}, MODE)
    fields = description['observation_fields']['policy_state']['fields_in_order']
    assert [(row['offset_start'], row['offset_stop_exclusive']) for row in fields] == [
        (0, 9), (9, 18), (18, 27), (27, 36), (36, 43), (43, 50), (50, 57), (57, 60), (60, 63), (63, 66)]
    assert [row['field'] for row in fields] == [
        'agent.panda_wristcam-0.qpos', 'agent.panda_wristcam-0.qvel',
        'agent.panda_wristcam-1.qpos', 'agent.panda_wristcam-1.qvel',
        'extra.left_arm_tcp', 'extra.right_arm_tcp', 'extra.cube_pose',
        'extra.left_arm_tcp_to_cube_pos', 'extra.right_arm_tcp_to_cube_pos', 'extra.cube_to_goal_pos']
    assert description['robot_id'] == ['panda_wristcam', 'panda_wristcam']
    assert description['command_fields']['environment_action']['agent_slices'] == {
        'panda_wristcam-0': [0, 8], 'panda_wristcam-1': [8, 16]}
    assert 'right_agent.is_static(0.2)' in description['native_success_definition']
    assert '0.025' in description['native_success_definition']
    assert 'pi/4,.04,.04' in description['native_initialization']


@pytest.mark.parametrize('field', ['obs__panda_wristcam-1_qpos', 'obs__panda_wristcam-1_qvel',
                                  'state__articulations_panda_wristcam-agent-1', 'obs__rgb_' + CAMERAS[2]])
def test_capture_rejects_missing_second_arm_or_camera(tmp_path, monkeypatch, field):
    frame = {**{'obs__rgb_' + name: image(0)[0] for name in CAMERAS},
             **{f'obs__{key}_{name}': np.zeros(9, np.float32) for key in AGENT_KEYS for name in ('qpos', 'qvel')},
             **{f'state__articulations_panda_wristcam-agent-{i}': np.zeros(31, np.float32) for i in range(2)}}
    del frame[field]
    monkeypatch.setattr(provider, 'observation_frame', lambda *args: frame)
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: {}))
    with pytest.raises(ValueError):
        provider.capture(env, np.zeros((1, 66), np.float32))


def test_generate_uses_official_wrapper_gpu_tuple_and_native100_horizon(tmp_path, monkeypatch, official_action):
    from local_platform.runners import maniskill
    env, binding = recording_fixture(tmp_path, official_action, terminal=100)
    native = env.unwrapped
    runtime, package = tmp_path / 'runtime', tmp_path / 'mani_skill'
    initialization = tmp_path / 'transforms3d'
    binding.update(package_root=str(package), runtime_root=str(runtime), source={'sha256': 'source'},
        checkpoint={'sha256': 'checkpoint'}, metadata={'sha256': 'metadata'},
        initialization_dependencies={'transforms3d': {'module_root': str(initialization), 'version': '0.4.2'}})
    raw = np.linspace(-3, 4, 16, dtype=np.float32)[None]
    calls = {}

    def make(task, **kwargs):
        calls.update(task=task, **kwargs)
        return native

    def wrap(actual):
        assert actual is native
        calls['wrapped'] = True
        return env

    download = NS(prompt_yes_no=object())
    original_prompt = download.prompt_yes_no
    torch = NS(cuda=NS(is_available=lambda: True), set_num_threads=lambda _: None, no_grad=nullcontext)
    transforms = NS(__file__=str(initialization / '__init__.py'), euler=NS(__file__=str(initialization / 'euler.py')),
                    quaternions=NS(__file__=str(initialization / 'quaternions.py')))
    flatten = NS(__file__=str(package / 'utils/wrappers/flatten.py'), FlattenActionSpaceWrapper=wrap)
    modules = {'gymnasium': NS(make=make), 'torch': torch, 'transforms3d': transforms, 'mani_skill.envs': NS(),
        'mani_skill.utils': NS(download_asset=download), 'mani_skill.utils.wrappers': NS(flatten=flatten),
        'mani_skill.utils.wrappers.flatten': flatten,
        'mani_skill.utils.registration': NS(REGISTERED_ENVS={'TwoRobotPickCube-v1': object()})}
    original_import = builtins.__import__
    monkeypatch.setattr(builtins, '__import__', lambda name, *args, **kwargs: modules[name] if name in modules else original_import(name, *args, **kwargs))
    monkeypatch.setattr(provider.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(provider.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(provider, '_runtime_paths', lambda _: (runtime / '.runtimes/assets/maniskill', tmp_path))
    monkeypatch.setattr(provider, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(provider, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(provider, 'generation_loop', lambda spec, output, emit, candidate, **kwargs:
                        candidate(0, 42, float('inf'), 30000000))
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='TwoRobotPickCube-v1', robot_id=list(ROBOT_UIDS),
        method='POLICY_ROLLOUT', backend_id='sapien', provider=provider.PROVIDER, control_mode=MODE)
    data, description, quality, provenance = provider.generate(dict(recipe=recipe, request={'max_steps': 150},
        execution={'ppo_two_robot_pick_native_assets': binding}), tmp_path, None)
    assert native.closed and native.steps == 100 and calls['wrapped']
    assert calls['robot_uids'] == ('panda_wristcam', 'panda_wristcam')
    assert calls['sim_backend'] == 'physx_cuda' and calls['max_episode_steps'] == 100
    assert calls['num_envs'] == 1 and calls['reward_mode'] == 'normalized_dense'
    assert data['obs__policy_state'].shape == (101, 66)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 100, axis=0))
    assert quality['native_success'] and provenance['action_dimension'] == 16
    assert all(row['frames'] == 101 for row in quality['cameras'].values())
    assert description['robot_id'] == ['panda_wristcam', 'panda_wristcam']
    assert download.prompt_yes_no is original_prompt


def test_catalog_real_robot_list_and_identity_gate(tmp_path, monkeypatch):
    from local_platform.runners import maniskill
    evidence, calls, identity = {}, [], {'fixed': 'publication'}
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: identity)

    def missing(task, root, robot):
        assert isinstance(robot, str)
        calls.append(robot)
        return []

    monkeypatch.setattr(maniskill, 'missing_assets', missing)
    assert list(assets.MODES) == [MODE]
    recipe_id = assets.MODES[MODE]['recipe_id']
    get_item = lambda: catalog.get_catalog(recipe_ids=[recipe_id])['items'][0]
    first = get_item()
    assert not first['available'] and first['robot_id'] == ['panda_wristcam', 'panda_wristcam']
    assert calls == ['panda_wristcam', 'panda_wristcam']
    evidence[recipe_id] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    assert get_item()['available']
    identity['fixed'] = 'changed'
    assert not get_item()['available']
    assert provider_registry.load_provider(provider.PROVIDER) is provider


def test_invalid_single_robot_or_recipe_fails_before_native_import(monkeypatch):
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='TwoRobotPickCube-v1', robot_id=list(ROBOT_UIDS),
        method='POLICY_ROLLOUT', backend_id='sapien', provider=provider.PROVIDER, control_mode=MODE)
    original_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding imported native runtime')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', guarded)
    for field, bad in [('robot_id', 'panda_wristcam'), ('robot_id', ['panda', 'panda']),
                       ('control_mode', 'pd_joint_pos'), ('task_id', 'PickCube-v1'), ('id', 'unpublished')]:
        with pytest.raises(ValueError, match='binding'):
            provider.generate(dict(recipe={**recipe, field: bad}, request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation48', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent66(tmp_path, monkeypatch, damage):
    mode = MODE
    body = b'TwoRobotPickCube synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((16, 66), dtype=np.float32))}
    if damage == 'observation48':
        weights['actor.weight'] = Tensor(np.zeros((16, 48), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unknown'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((16, 66), dtype=np.float64))
    elif damage == 'nonfinite':
        weights['actor.weight'].data[0, 0] = np.inf

    class Agent:
        def __init__(self, n_obs, n_act, device):
            calls.append((n_obs, n_act, device))
            self.expected = {'actor.weight': Tensor(np.zeros((n_act, n_obs), dtype=np.float32))}

        def state_dict(self):
            return self.expected

        def load_state_dict(self, actual, *, strict):
            assert actual is weights and strict is True
            self.loaded = True

        def eval(self):
            self.evaluation = True

        def requires_grad_(self, enabled):
            self.grad_enabled = enabled

    def load(stream, *, map_location, weights_only):
        assert stream.read() == body and map_location == 'cpu' and weights_only is True
        return weights

    torch = NS(Tensor=Tensor, isfinite=lambda value: np.isfinite(value.data), load=load)
    monkeypatch.setattr(policy, 'load_agent_class', lambda source, actual_torch: Agent)
    binding = {'control_mode': mode, 'checkpoint': {'path': str(checkpoint)}, 'source': {'path': '/official/ppo_fast.py'}}
    if damage:
        with pytest.raises(ValueError, match='tensor schema or finite values'):
            policy.load_policy(binding, torch)
    else:
        loaded = policy.load_policy(binding, torch)
        assert loaded.loaded and loaded.evaluation and loaded.grad_enabled is False
    assert calls == [(66, 16, 'cpu')]
    checkpoint.write_bytes(b'x' * len(body))
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy(binding, object())


@pytest.mark.parametrize('damage', ['source', 'checkpoint', 'metadata', 'native_source'])
def test_changed_official_input_cannot_reach_scene_loading(tmp_path, monkeypatch, damage):
    mode = 'pd_joint_delta_pos'
    fixed = assets.MODES[mode]
    package = tmp_path / 'mani_skill'

    def bound_file(path, root, fresh):
        if path.name == fixed['checkpoint_name']:
            digest, size = fixed['checkpoint_sha256'], fixed['checkpoint_bytes']
            if damage == 'checkpoint':
                digest = '0' * 64
        elif path.name == fixed['metadata_name']:
            digest, size = fixed['metadata_sha256'], fixed['metadata_bytes']
            if damage == 'metadata':
                digest = '0' * 64
        elif path.name == 'ppo_fast.py':
            digest, size = assets.SOURCE_SHA256, 1
            if damage == 'source':
                digest = '0' * 64
        else:
            digest, size = assets.NATIVE_SHA256[path.relative_to(package).as_posix()], 1
            if path.name == 'two_robot_pick_cube.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match={'source': 'source/checkpoint', 'checkpoint': 'source/checkpoint',
                                          'metadata': 'official metadata', 'native_source': 'native source'}[damage]):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


def test_transforms3d_initialization_binding_detects_code_changes_and_missing_files(tmp_path, monkeypatch):
    module = tmp_path / 'transforms3d'
    module.mkdir()
    for filename in ('__init__.py', 'euler.py', 'quaternions.py', '_version.py'):
        (module / filename).write_text('# fixed initialization dependency\n')
    metadata = tmp_path / 'transforms3d-0.4.2.dist-info/METADATA'
    metadata.parent.mkdir()
    metadata.write_text('Name: transforms3d\nVersion: 0.4.2\n')
    dist = NS(metadata={'Name': 'transforms3d'}, version='0.4.2',
              files=[metadata.relative_to(tmp_path)], locate_file=lambda path: tmp_path / path)
    monkeypatch.setattr(assets.importlib.metadata, 'distributions', lambda **kwargs: [dist])
    bound = assets.initialization_dependency_identity(tmp_path, fresh=True)
    assert bound['transforms3d']['version'] == '0.4.2'
    assert set(bound['transforms3d']['files']) == {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'}
    (module / 'euler.py').write_text('# changed initialization implementation\n')
    changed = assets.initialization_dependency_identity(tmp_path, fresh=True)
    assert changed != bound
    frozen = dict(control_mode='pd_joint_delta_pos', runtime_root=str(tmp_path), package_root=str(tmp_path),
                  initialization_dependencies=bound)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: dict(frozen, initialization_dependencies=changed))
    with pytest.raises(ValueError, match='initialization dependency'):
        assets.verify_assets(frozen, 'pd_joint_delta_pos')
    (module / 'euler.py').unlink()
    with pytest.raises(ValueError, match='source is incomplete'):
        assets.initialization_dependency_identity(tmp_path, fresh=True)
