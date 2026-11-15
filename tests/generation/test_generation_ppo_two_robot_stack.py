"""Task-specific native state, stack success, initialization and PPO recording contracts."""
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

from local_platform.generation import catalog, native_ppo_two_robot_stack as provider, provider_registry
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.native_ppo_two_robot_stack import assets, policy
from local_platform.generation.native_ppo_two_robot_stack.validation import (
    ARM_JOINTS, FINGER_JOINTS, AGENT_KEYS, CAMERAS, ROBOT_UIDS, validate_native, recording_quality)
from local_platform.generation.acceptance import admission_evidence_fields
from tests.generation.test_generation_ppo_two_robot_pick import native_fixture as dual_native_fixture, image

MODE = 'pd_joint_delta_pos'
# Bind at collection, before unrelated legacy tests mutate SIM_PLATFORM_RUNTIME_ROOT.
# The explicit test override also supports focused runs from a separate worktree.
FIXTURE_RUNTIME = Path(os.environ.get('SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT',
    os.environ.get('SIM_PLATFORM_RUNTIME_ROOT', str(catalog.ROOT))))


def fixed_source(relative):
    paths = list((FIXTURE_RUNTIME / '.runtimes/envs/maniskill/lib').glob('python*/site-packages/mani_skill/' + relative))
    if len(paths) != 1:
        pytest.skip('Pinned ManiSkill source fixture is not installed; no native engine is required')
    source = paths[0].read_bytes()
    assert hashlib.sha256(source).hexdigest() == assets.NATIVE_SHA256[relative]
    return paths[0], source


@pytest.fixture
def official_action():
    """Reuse the original wrapper proof through its actual pinned action method."""
    path, source = fixed_source('utils/wrappers/flatten.py')
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)
               and node.name == 'FlattenActionSpaceWrapper')
    action = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'action')
    namespace = {'common': NS(batch=lambda value: np.expand_dims(value, 0))}
    exec(compile(ast.Module(body=[action], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace['action']


def native_fixture(tmp_path):
    # The unchanged two-arm controller and wrist-camera matrix is covered by G6.1.9.
    env, binding = dual_native_fixture(tmp_path)
    native = env.unwrapped
    native.cube_half_size = np.full(3, .02, np.float32)
    native.goal_radius, native.robot_init_qpos_noise = .06, .02
    for name in ('cubeA', 'cubeB', 'goal_region'):
        setattr(native, name, NS(name=name))
    return env, binding


class Tensor(np.ndarray):
    def bool(self):
        return np.asarray(self, dtype=bool)


def tensor(value):
    return np.asarray(value, dtype=np.float64).view(Tensor)


@pytest.fixture
def task_methods():
    path, source = fixed_source('envs/tasks/tabletop/two_robot_stack_cube.py')
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)
               and node.name == 'TwoRobotStackCube')
    methods = [node for node in cls.body if isinstance(node, ast.FunctionDef)
               and node.name in {'evaluate', '_get_obs_extra', '_initialize_episode'}]
    for method in methods:
        method.returns = None
        for argument in method.args.args:
            argument.annotation = None
    torch = NS(linalg=NS(norm=lambda value, axis=None: tensor(np.linalg.norm(value, axis=axis))),
               abs=np.abs, logical_and=np.logical_and, device=lambda _: nullcontext(), zeros=np.zeros)
    namespace = {'torch': torch, 'np': np}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace


@pytest.mark.parametrize('xy,z,goal_distance,left_grasp,right_grasp,expected', [
    (0., .04, 0., False, False, True),
    (np.linalg.norm([.02, .02]) + .005, .04, 0., False, False, True),
    (np.linalg.norm([.02, .02]) + .005001, .04, 0., False, False, False),
    (0., .0449, 0., False, False, True),
    (0., .0451, 0., False, False, False),
    (0., .0349, 0., False, False, False),
    (0., .04, .059999, False, False, True),
    (0., .04, .06, False, False, False),
    (0., .04, 0., True, False, False),
    (0., .04, 0., False, True, False),
])
def test_native_stack_predicate_boundaries_and_each_grasp_flag(task_methods, xy, z, goal_distance,
                                                              left_grasp, right_grasp, expected):
    calls = []
    a, b = NS(pose=NS(p=tensor([[xy, 0, z]]))), NS(pose=NS(p=tensor([[0, 0, 0]])))
    def grasp(actor, required, value, arm):
        assert actor is required
        calls.append(arm)
        return np.array([value]).view(Tensor)
    native = NS(cubeA=a, cubeB=b, cube_half_size=tensor([.02] * 3), goal_radius=.06,
        goal_region=NS(pose=NS(p=tensor([[goal_distance, 0, .001]]))),
        left_agent=NS(is_grasping=lambda actor: grasp(actor, a, left_grasp, 'left')),
        right_agent=NS(is_grasping=lambda actor: grasp(actor, b, right_grasp, 'right')))
    result = task_methods['evaluate'](native)
    assert bool(result['success'][0]) is expected
    assert bool(result['is_cubeA_grasped'][0]) is left_grasp
    assert bool(result['is_cubeB_grasped'][0]) is right_grasp
    assert calls == ['left', 'right']  # No is_static API is available in this fixture.


def test_native_extra_state_and_profile_keep_exact_76d_insertion_order(task_methods):
    def pose(start):
        raw = np.arange(start, start + 7, dtype=np.float32)[None]
        return NS(raw_pose=raw, p=raw[:, :3])
    native = NS(obs_mode='state', left_agent=NS(tcp=NS(pose=pose(0))),
        right_agent=NS(tcp=NS(pose=pose(10))), cubeA=NS(pose=pose(20)), cubeB=NS(pose=pose(30)),
        goal_region=NS(pose=pose(40)))
    extra = task_methods['_get_obs_extra'](native, {})
    assert list(extra) == [name.removeprefix('extra.') for name, _ in provider.STATE_FIELDS[4:]]
    np.testing.assert_array_equal(extra['left_arm_tcp_to_cubeA_pos'], np.full((1, 3), 20))
    np.testing.assert_array_equal(extra['right_arm_tcp_to_cubeB_pos'], np.full((1, 3), 20))
    np.testing.assert_array_equal(extra['cubeA_to_cubeB_pos'], np.full((1, 3), 10))
    state = np.concatenate([np.arange(36, dtype=np.float32)[None], *extra.values()], axis=1)
    np.testing.assert_array_equal(provider.policy_state(state), state[0])
    description = provider.profile(NS(control_freq=20, sim_freq=100), {'initialization_dependencies': {}}, MODE)
    fields = description['observation_fields']['policy_state']['fields_in_order']
    assert [(item['offset_start'], item['offset_stop_exclusive']) for item in fields] == [
        (0, 9), (9, 18), (18, 27), (27, 36), (36, 43), (43, 50), (50, 53), (53, 60),
        (60, 67), (67, 70), (70, 73), (73, 76)]
    assert description['camera_binding']['base_camera'] == 'native look_at eye[0.3,0,0.6] target[-0.1,0,0.1]'
    assert description['command_fields']['environment_action']['agent_slices'] == {
        AGENT_KEYS[0]: [0, 8], AGENT_KEYS[1]: [8, 16]}
    assert 'y=-.1' in description['native_initialization'] and 'unused' in description['native_initialization']
    assert description['native_reward'].endswith('divided by 10')
    for bad in [state[:, :66], state.astype(np.float64), state[0], np.full_like(state, np.inf)]:
        with pytest.raises(ValueError):
            provider.policy_state(bad)
    raw = np.linspace(-4, 5, 16, dtype=np.float32)[None]
    np.testing.assert_array_equal(provider.raw_command(raw, MODE), raw[0])
    for bad in [raw.astype(np.float64), raw[0], raw[:, :8], np.full_like(raw, np.nan)]:
        with pytest.raises(ValueError):
            provider.raw_command(bad, MODE)


def test_native_initialization_preserves_unused_rng_draw_and_goal_negative_y(task_methods):
    rng, calls, poses, rotations = np.random.default_rng(42), [], {}, []
    def rand(shape):
        calls.append(tuple(shape))
        return rng.random(shape)
    def quaternions(count, **locks):
        rotations.append(locks)
        return np.full((count, 4), len(rotations), dtype=np.float32)
    task_methods['torch'].rand = rand
    task_methods['Pose'] = NS(create_from_pq=lambda **kwargs: NS(**kwargs))
    task_methods['random_quaternions'] = quaternions
    task_methods['euler2quat'] = lambda *args: ('euler2quat', *args)
    native = NS(device='cpu', table_scene=NS(initialize=lambda index: calls.append(('table', len(index)))),
        **{name: NS(set_pose=lambda pose, name=name: poses.__setitem__(name, pose))
           for name in ('cubeA', 'cubeB', 'goal_region')})
    task_methods['_initialize_episode'](native, np.array([0]), {})
    assert calls == [('table', 1), (1, 2), (1,), (1,), (1,), (1,), (1,)]
    assert rotations == [dict(lock_x=True, lock_y=True, lock_z=False)] * 2
    assert not np.array_equal(poses['cubeA'].q, poses['cubeB'].q)
    assert -.2 <= poses['cubeA'].p[0, 1] <= -.1
    assert .1 <= poses['cubeB'].p[0, 1] <= .2
    np.testing.assert_array_equal(poses['goal_region'].p[:, 1:], [[-.1, .001]])
    assert poses['goal_region'].q == ('euler2quat', 0, np.pi / 2, 0)


@pytest.mark.parametrize('damage', ['goal_radius', 'half_size', 'noise', 'actor_name'])
def test_native_task_geometry_and_initialization_are_bound(tmp_path, damage):
    env, binding = native_fixture(tmp_path)
    validate_native(env, binding, MODE)
    native = env.unwrapped
    if damage == 'goal_radius':
        native.goal_radius = .061
    elif damage == 'half_size':
        native.cube_half_size[0] = .021
    elif damage == 'noise':
        native.robot_init_qpos_noise = 0
    else:
        native.cubeB.name = 'cubeA'
    with pytest.raises(ValueError, match='cubes, goal radius or initialization noise'):
        validate_native(env, binding, MODE)


@pytest.mark.parametrize('field', ['state__actors_cubeA', 'state__actors_cubeB', 'state__actors_goal_region',
    'obs__panda_wristcam-1_qpos', 'state__articulations_panda_wristcam-agent-1', 'obs__rgb_' + CAMERAS[2]])
def test_capture_requires_both_cubes_goal_both_arms_and_three_cameras(monkeypatch, field):
    frame = {**{'obs__rgb_' + name: image(0)[0] for name in CAMERAS},
        **{f'obs__{key}_{name}': np.zeros(9, np.float32) for key in AGENT_KEYS for name in ('qpos', 'qvel')},
        **{f'state__articulations_panda_wristcam-agent-{i}': np.zeros(31, np.float32) for i in range(2)},
        **{'state__actors_' + name: np.zeros(13, np.float32) for name in ('cubeA', 'cubeB', 'goal_region')}}
    monkeypatch.setattr(provider, 'observation_frame', lambda *args: frame)
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: {}))
    provider.capture(env, np.zeros((1, 76), np.float32))
    del frame[field]
    with pytest.raises(ValueError):
        provider.capture(env, np.zeros((1, 76), np.float32))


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
        'actors': {name: np.full((1, 13), native.steps + i, dtype=np.float32) for i, name in enumerate(('cubeA', 'cubeB', 'goal_region'))}}

    def reset(*, seed):
        assert seed == 42
        return np.arange(76, dtype=np.float32)[None], {'success': False}

    def step(command):
        native.observed.append(deepcopy(command))
        native.steps += 1
        return np.arange(76, dtype=np.float32)[None] + native.steps, .25, False, native.steps == terminal, {
            'success': native.steps == terminal, 'is_cubeA_on_cubeB': native.steps == terminal,
            'cubeB_placed': native.steps == terminal, 'is_cubeA_grasped': False, 'is_cubeB_grasped': False}

    native.reset, native.step = reset, step
    native.close = lambda: setattr(native, 'closed', True)
    env.reset, env.close = reset, native.close
    env.step = lambda command: native.step(official_action(env, command))
    return env, binding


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
        'mani_skill.utils.registration': NS(REGISTERED_ENVS={'TwoRobotStackCube-v1': object()})}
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
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='TwoRobotStackCube-v1', robot_id=list(ROBOT_UIDS),
        method='POLICY_ROLLOUT', backend_id='sapien', provider=provider.PROVIDER, control_mode=MODE)
    data, description, quality, provenance = provider.generate(dict(recipe=recipe, request={'max_steps': 150},
        execution={'ppo_two_robot_stack_native_assets': binding}), tmp_path, None)
    assert native.closed and native.steps == 100 and calls['wrapped']
    assert calls['robot_uids'] == ('panda_wristcam', 'panda_wristcam')
    assert calls['sim_backend'] == 'physx_cuda' and calls['max_episode_steps'] == 100
    assert calls['num_envs'] == 1 and calls['reward_mode'] == 'normalized_dense'
    assert data['obs__policy_state'].shape == (101, 76)
    assert all(data['state__actors_' + name].shape == (101, 13) for name in ('cubeA', 'cubeB', 'goal_region'))
    assert quality['native_success_info'] == dict(is_cubeA_grasped=False, is_cubeB_grasped=False,
        is_cubeA_on_cubeB=True, cubeB_placed=True, success=True)
    for command in native.observed:
        np.testing.assert_array_equal(command[AGENT_KEYS[0]], raw[:, :8])
        np.testing.assert_array_equal(command[AGENT_KEYS[1]], raw[:, 8:])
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
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='TwoRobotStackCube-v1', robot_id=list(ROBOT_UIDS),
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


@pytest.mark.parametrize('damage', [None, 'observation66', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent76(tmp_path, monkeypatch, damage):
    mode = MODE
    body = b'TwoRobotStackCube synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((16, 76), dtype=np.float32))}
    if damage == 'observation66':
        weights['actor.weight'] = Tensor(np.zeros((16, 66), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unknown'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((16, 76), dtype=np.float64))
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
    assert calls == [(76, 16, 'cpu')]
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
            if path.name == 'two_robot_stack_cube.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match={'source': 'source/checkpoint', 'checkpoint': 'source/checkpoint',
                                          'metadata': 'official metadata', 'native_source': 'native source'}[damage]):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)
