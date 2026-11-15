"""ANYmalC state, native failure boundaries, floating root and raw PPO recording."""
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

from tests.generation.ppo_native_types import CONTROLLERS, native_controller_types as native_controller_types

from local_platform.generation import catalog, native_ppo_anymal_reach as provider, provider_registry
from local_platform.generation.acceptance import admission_evidence_fields
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.native_ppo_anymal_reach import assets, policy
from local_platform.generation.native_ppo_anymal_reach.validation import (
    JOINTS, STANDING_QPOS, validate_native, recording_quality)

MODE = 'pd_joint_delta_pos'
# Capture before unrelated legacy tests can leak SIM_PLATFORM_RUNTIME_ROOT.
FIXTURE_RUNTIME = Path(os.environ.get('SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT',
    os.environ.get('SIM_PLATFORM_RUNTIME_ROOT', str(catalog.ROOT))))


def source_methods(relative, class_name, names, namespace):
    paths = list((FIXTURE_RUNTIME / '.runtimes/envs/maniskill/lib').glob('python*/site-packages/mani_skill/' + relative))
    if len(paths) != 1:
        pytest.skip('Pinned ManiSkill source fixture is not installed; no native engine is required')
    source = paths[0].read_bytes()
    assert hashlib.sha256(source).hexdigest() == assets.NATIVE_SHA256[relative]
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == class_name)
    methods = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == set(names)
    for method in methods:
        method.returns, method.decorator_list = None, []
        for argument in method.args.args:
            argument.annotation = None
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(paths[0]), 'exec'), namespace)
    return namespace


@pytest.fixture
def task_methods():
    torch = NS(linalg=NS(norm=lambda value, axis=None: np.linalg.norm(value, axis=axis)),
               device=lambda _: nullcontext(), zeros=np.zeros)
    return source_methods('envs/tasks/quadruped/quadruped_reach.py', 'QuadrupedReachEnv',
        ['evaluate', '_get_obs_extra', '_initialize_episode'], {'torch': torch, 'np': np})


@pytest.mark.parametrize('distance,fallen,success', [(.349999, False, True), (.35, False, False),
    (.350001, False, False), (0., True, False), (.1, True, False)])
def test_native_reach_strict_boundary_and_fallen(task_methods, distance, fallen, success):
    native = NS(goal=NS(pose=NS(p=np.array([[distance, 0, 99]]))),
        agent=NS(robot=NS(pose=NS(p=np.zeros((1, 3)))), is_fallen=lambda: np.array([fallen])))
    info = task_methods['evaluate'](native)
    assert bool(info['success'][0]) is success
    assert bool(info['fail'][0]) is fallen
    assert bool(info['reached_goal'][0]) is (distance < .35)


@pytest.mark.parametrize('force,fallen', [(1., False), (1.000001, True), (.999999, False)])
def test_native_fall_uses_only_base_contact_force(force, fallen):
    class Norm(np.ndarray):
        def max(self, axis):
            return NS(values=np.asarray(self).max(axis=axis))
    calls = []
    torch = NS(norm=lambda value, dim: np.linalg.norm(value, axis=dim).view(Norm))
    native = NS(robot=NS(get_net_contact_forces=lambda names: calls.append(names) or np.array([[[force, 0, 0]]])))
    methods = source_methods('agents/robots/anymal/anymal_c.py', 'ANYmalC', ['is_fallen'], {'torch': torch})
    assert bool(methods['is_fallen'](native)[0]) is fallen
    assert calls == [['base']]


def test_native_state35_keeps_velocity_order_and_success_field(task_methods):
    native = NS(obs_mode_struct=NS(use_state=True), goal=NS(pose=NS(p=np.array([[4, 5, 6]], np.float32))),
        agent=NS(robot=NS(pose=NS(p=np.array([[1, 2, 3]], np.float32)),
            root_linear_velocity=np.array([[7, 8, 9]], np.float32),
            root_angular_velocity=np.array([[10, 11, 12]], np.float32))))
    extra = task_methods['_get_obs_extra'](native, {'success': np.array([False]), 'reached_goal': np.array([True])})
    assert list(extra) == [name.removeprefix('extra.') for name, _ in provider.STATE_FIELDS[2:]]
    assert not extra['reached_goal'][0]
    state = np.concatenate([np.arange(24, dtype=np.float32)[None],
        *[np.asarray(value, np.float32).reshape(1, -1) for value in extra.values()]], axis=1)
    np.testing.assert_array_equal(provider.policy_state(state), state[0])
    np.testing.assert_array_equal(state[0, 24:31], [7, 8, 9, 10, 11, 12, 0])
    np.testing.assert_array_equal(state[0, 31:], [4, 5, 3, 3])
    description = provider.profile(NS(control_freq=20, sim_freq=100, agent=NS(robot=NS(
        get_active_joints=lambda: [NS(name=name) for name in JOINTS]))), {'initialization_dependencies': {}}, MODE)
    assert [(f['offset_start'], f['offset_stop_exclusive']) for f in description['observation_fields']['policy_state']['fields_in_order']] == [
        (0, 12), (12, 24), (24, 27), (27, 30), (30, 31), (31, 33), (33, 35)]
    assert description['camera_names'] == ['base_camera']
    assert description['command_fields']['environment_action']['order'] == JOINTS
    assert 'no velocity swap' in description['compatibility_scope']
    for bad in [state[:, :34], state.astype(np.float64), state[0], np.full_like(state, np.inf)]:
        with pytest.raises(ValueError):
            provider.policy_state(bad)
    raw = np.linspace(-4, 5, 12, dtype=np.float32)[None]
    np.testing.assert_array_equal(provider.raw_command(raw, MODE), raw[0])
    for bad in [raw.astype(np.float64), raw[0], raw[:, :8], np.full_like(raw, np.nan)]:
        with pytest.raises(ValueError):
            provider.raw_command(bad, MODE)


def test_native_initialization_preserves_standing_and_two_random_draws(task_methods):
    rng, calls, poses = np.random.default_rng(42), [], {}
    def rand(*, size):
        calls.append(size)
        return rng.random(size)
    task_methods['torch'].rand = rand
    task_methods['Pose'] = NS(create_from_pq=lambda xyz: xyz)
    standing = NS(pose=object(), qpos=np.asarray(STANDING_QPOS))
    robot = NS(set_pose=lambda pose: poses.__setitem__('root', pose), set_qpos=lambda q: poses.__setitem__('qpos', q))
    native = NS(device='cpu', agent=NS(robot=robot, keyframes={'standing': standing}),
                goal=NS(set_pose=lambda pose: poses.__setitem__('goal', pose)))
    task_methods['_initialize_episode'](native, np.array([0]), {})
    assert calls == [(1,), (1,)]
    assert poses['root'] is standing.pose and poses['qpos'] is standing.qpos
    expected = np.random.default_rng(42)
    np.testing.assert_array_equal(poses['goal'], [[expected.random() + 2, expected.random() * 2 - 1, 0]])


def image(step):
    result = np.full((1, 128, 128, 3), step % 255, np.uint8)
    result[:, 0, 0] = (step + 80) % 255
    return result


def native_fixture(tmp_path):
    cfg = NS(joint_names=JOINTS, lower=-.225, upper=.225, stiffness=80, damping=2, force_limit=100,
        friction=0, use_delta=True, use_target=False, interpolate=False, normalize_action=True, drive_mode='force')
    body = CONTROLLERS['PDJointPosController']()
    body.config, body.active_joint_indices = cfg, np.arange(12)
    body.joints = [NS(name=name) for name in JOINTS]
    links = [NS(name='base', disable_gravity=np.array([False]))] + [NS(disable_gravity=np.array([True])) for _ in range(12)]
    robot = NS(name='anymal_c', links=links, fixed_root_link=np.array([False]),
        get_active_joints=lambda: [NS(name=name) for name in JOINTS])
    space = NS(shape=(12,), dtype=np.float32, low=-np.ones(12), high=np.ones(12))
    agent = NS(uid='anymal_c', joint_names=JOINTS, robot=robot, urdf_path=str(tmp_path / 'anymal.urdf'),
        control_mode=MODE, single_action_space=space, fix_root_link=False, disable_self_collisions=True,
        _controller_configs={MODE: {'balance_passive_force': False}},
        controller=NS(controllers={'body': body}, action_mapping={'body': (0, 12)}))
    camera = NS(uid='base_camera', width=128, height=128, fov=np.pi/2, near=.01, far=100,
        intrinsic=None, shader_pack='minimal', entity_uid=None, mount=links[0], pose=NS(raw_pose=np.arange(7)))
    native = type('AnymalCReachEnv', (), {'__module__': 'mani_skill.envs.tasks.quadruped.quadruped_reach'})()
    native.__dict__.update(agent=agent, robot_uids='anymal_c', control_mode=MODE, obs_mode='state',
        gpu_sim_enabled=True, num_envs=1, control_freq=20, sim_freq=100, single_action_space=space,
        default_qpos=np.asarray(STANDING_QPOS), goal=NS(name='goal'), _UNDESIRED_CONTACT_LINK_NAMES=JOINTS[8:],
        _sensor_configs={'base_camera': camera}, _sensors={'base_camera': NS(config=camera)},
        _default_sensor_configs=[deepcopy(camera)])
    native.unwrapped = native
    return native, {'robot_uid': 'anymal_c', 'urdf_path': agent.urdf_path}


@pytest.mark.parametrize('damage', ['root_gravity', 'nonroot_gravity', 'fixed_root', 'camera_mount', 'joint_order', 'drive', 'passive_force'])
def test_native_quadruped_binding_rejects_physics_camera_or_controller_changes(tmp_path, damage):
    native, binding = native_fixture(tmp_path)
    validate_native(native, binding, MODE)
    if damage == 'root_gravity':
        native.agent.robot.links[0].disable_gravity = True
    elif damage == 'nonroot_gravity':
        native.agent.robot.links[1].disable_gravity = False
    elif damage == 'fixed_root':
        native.agent.robot.fixed_root_link = True
    elif damage == 'camera_mount':
        native._sensor_configs['base_camera'].mount = None
    elif damage == 'joint_order':
        native.agent.joint_names = list(reversed(JOINTS))
    elif damage == 'drive':
        native.agent.controller.controllers['body'].config.force_limit = 80
    else:
        native.agent._controller_configs[MODE]['balance_passive_force'] = True
    with pytest.raises(ValueError):
        validate_native(native, binding, MODE)


@pytest.mark.parametrize('field', ['obs__qpos', 'obs__qvel', 'state__articulations_anymal_c', 'state__actors_goal', 'obs__rgb_base_camera'])
def test_capture_requires_full_quadruped_root_goal_and_camera(monkeypatch, field):
    frame = {'obs__rgb_base_camera': image(0)[0], 'obs__qpos': np.zeros(12, np.float32),
        'obs__qvel': np.zeros(12, np.float32), 'state__articulations_anymal_c': np.zeros(37, np.float32),
        'state__actors_goal': np.zeros(13, np.float32)}
    monkeypatch.setattr(provider, 'observation_frame', lambda *args: frame)
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: {}))
    provider.capture(env, np.zeros((1, 35), np.float32))
    del frame[field]
    with pytest.raises(ValueError):
        provider.capture(env, np.zeros((1, 35), np.float32))


@pytest.mark.parametrize('ending,reason', [('failure', 'native_terminated'), ('horizon', 'native_horizon'), ('success', 'native_success')])
def test_raw_recorder_handles_time_limit_without_attribute_forwarding(ending, reason):
    command = np.linspace(-3, 4, 12, dtype=np.float32)
    seen = []
    success = ending == 'success'
    env = NS(single_action_space=NS(shape=(12,)), control_timestep=.05)
    env.unwrapped = env
    env.reset = lambda **kwargs: (np.zeros((1, 35), np.float32), {'success': False})
    env.step = lambda raw: (seen.append(raw.copy()) or np.ones((1, 35), np.float32), .25,
        ending == 'failure', ending == 'horizon', {'success': success, 'fail': ending == 'failure'})
    class TimeLimitLike:
        # Gym's time-limit wrapper exposes unwrapped without forwarding arbitrary attributes.
        def __init__(self, native):
            self.unwrapped = native

        def reset(self, **kwargs):
            return self.unwrapped.reset(**kwargs)

        def step(self, action):
            return self.unwrapped.step(action)

    wrapped = TimeLimitLike(env)
    assert not hasattr(wrapped, 'single_action_space')
    assert wrapped.unwrapped.single_action_space.shape == (12,)
    buffer = EpisodeBuffer(200, 100000, float('inf'))
    recording = provider.RawPolicyRecordingEnv(wrapped, buffer, 42, capture=lambda env, obs: {'obs__policy_state': obs[0]})
    recording.reset(seed=42)
    with pytest.raises(CandidateStop) as stopped:
        recording.step(command)
    assert stopped.value.reason == reason and stopped.value.success is success
    np.testing.assert_array_equal(seen[0], command)
    np.testing.assert_array_equal(buffer.commands[0]['command__environment_action'], command)
    assert len(buffer.frames) == 2 and np.all(buffer.frames[-1]['obs__policy_state'] == 1)
    assert buffer.terminated == [ending != 'horizon']
    assert buffer.truncated == [ending == 'horizon']


def test_initial_success_and_fake_rgb_cannot_be_accepted():
    env = NS(reset=lambda **kwargs: (None, {'success': True}))
    buffer = EpisodeBuffer(200, 100000, float('inf'))
    recording = provider.RawPolicyRecordingEnv(env, buffer, 42)
    with pytest.raises(CandidateStop) as stopped:
        recording.reset(seed=42)
    assert stopped.value.reason == 'initial_state_success' and not buffer.frames
    for images in [np.zeros((3, 128, 128, 3), np.uint8), np.repeat(image(0), 3, axis=0),
                   np.concatenate([image(0), image(1)])]:
        with pytest.raises(ValueError):
            recording_quality({'obs__rgb_base_camera': images}, 2)
    assert recording_quality({'obs__rgb_base_camera': np.concatenate([image(i) for i in range(3)])}, 2)['base_camera']['frames'] == 3


def test_generate_gpu_single_env_native200_and_complete_recording(tmp_path, monkeypatch):
    from local_platform.runners import maniskill
    native, binding = native_fixture(tmp_path)
    native.control_timestep, native.device, native.steps, native.closed = .05, 'fixture-device', 0, False
    native.observed = []
    native.agent.get_proprioception = lambda: {field: np.full((1, 12), native.steps, np.float32) for field in ('qpos', 'qvel')}
    native._get_obs_sensor_data = lambda: {'base_camera': {'rgb': image(native.steps)}}
    native.get_state_dict = lambda: {'articulations': {'anymal_c': np.full((1, 37), native.steps, np.float32)},
        'actors': {'goal': np.full((1, 13), native.steps, np.float32)}}
    native.reset = lambda **kwargs: (np.arange(35, dtype=np.float32)[None], {'success': False})
    def step(command):
        native.observed.append(command.copy())
        native.steps += 1
        return np.arange(35, dtype=np.float32)[None] + native.steps, .25, False, native.steps == 200, {
            'success': native.steps == 200, 'fail': False, 'reached_goal': native.steps == 200,
            'is_fallen': False, 'robot_to_goal_dist': .1 if native.steps == 200 else 2.}
    native.step, native.close = step, lambda: setattr(native, 'closed', True)
    runtime, package, sapien = tmp_path / 'runtime', tmp_path / 'mani_skill', tmp_path / 'sapien'
    initialization = tmp_path / 'transforms3d'
    binding.update(package_root=str(package), runtime_root=str(runtime), sapien_package_root=str(sapien),
        source={'sha256': 'source'}, checkpoint={'sha256': 'checkpoint'}, metadata={'sha256': 'metadata'},
        initialization_dependencies={'transforms3d': {'module_root': str(initialization), 'version': '0.4.2'}})
    raw = np.linspace(-3, 4, 12, dtype=np.float32)[None]
    calls = {}
    def make(task, **kwargs):
        calls.update(task=task, **kwargs)
        return native
    download = NS(prompt_yes_no=object())
    original_prompt = download.prompt_yes_no
    torch = NS(cuda=NS(is_available=lambda: True), set_num_threads=lambda _: None, no_grad=nullcontext)
    transforms = NS(__file__=str(initialization / '__init__.py'), euler=NS(__file__=str(initialization / 'euler.py')),
                    quaternions=NS(__file__=str(initialization / 'quaternions.py')))
    wrappers = NS(actor_builder=NS(__file__=str(sapien / 'wrapper/actor_builder.py')),
                  urdf_loader=NS(__file__=str(sapien / 'wrapper/urdf_loader.py')))
    modules = {'gymnasium': NS(make=make), 'torch': torch, 'transforms3d': transforms, 'mani_skill.envs': NS(),
        'mani_skill.utils': NS(download_asset=download), 'sapien.wrapper': wrappers,
        'mani_skill.utils.registration': NS(REGISTERED_ENVS={'AnymalC-Reach-v1': object()})}
    original_import = builtins.__import__
    monkeypatch.setattr(builtins, '__import__', lambda name, *args, **kwargs: modules[name] if name in modules else original_import(name, *args, **kwargs))
    monkeypatch.setattr(provider.importlib.metadata, 'version', lambda name: '3.0.3' if name == 'sapien' else '3.0.1')
    monkeypatch.setattr(provider.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(provider, '_runtime_paths', lambda _: (runtime / '.runtimes/assets/maniskill', tmp_path))
    monkeypatch.setattr(provider, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(provider, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(provider, 'generation_loop', lambda spec, output, emit, candidate, **kwargs:
                        candidate(0, 42, float('inf'), 30000000))
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='AnymalC-Reach-v1', robot_id='anymal_c',
        method='POLICY_ROLLOUT', backend_id='sapien', provider=provider.PROVIDER, control_mode=MODE)
    data, description, quality, provenance = provider.generate(dict(recipe=recipe, request={'max_steps': 2000},
        execution={'ppo_anymal_reach_native_assets': binding}), tmp_path, None)
    assert native.closed and native.steps == 200 and calls['robot_uids'] == 'anymal_c'
    assert calls['sim_backend'] == 'physx_cuda' and calls['max_episode_steps'] == 200
    assert calls['num_envs'] == 1 and calls['reward_mode'] == 'normalized_dense'
    assert data['obs__policy_state'].shape == (201, 35)
    assert data['state__articulations_anymal_c'].shape == (201, 37)
    assert data['state__actors_goal'].shape == (201, 13)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 200, axis=0))
    np.testing.assert_array_equal(np.stack(native.observed), np.repeat(raw, 200, axis=0))
    assert quality['native_success_info'] == dict(success=True, fail=False, reached_goal=True, is_fallen=False, robot_to_goal_dist=.1)
    assert quality['cameras']['base_camera']['frames'] == 201
    assert provenance['action_dimension'] == 12 and description['robot_id'] == 'anymal_c'
    assert download.prompt_yes_no is original_prompt


def test_catalog_identity_gate_and_single_registered_task(tmp_path, monkeypatch):
    from local_platform.runners import maniskill
    evidence, identity = {}, {'fixed': 'publication'}
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: identity)
    monkeypatch.setattr(maniskill, 'missing_assets', lambda task, root, robot: [] if robot == 'anymal_c' else ['wrong robot'])
    assert list(assets.MODES) == [MODE]
    recipe_id = assets.MODES[MODE]['recipe_id']
    get_item = lambda: catalog.get_catalog(recipe_ids=[recipe_id])['items'][0]
    first = get_item()
    assert not first['available'] and first['robot_id'] == 'anymal_c'
    evidence[recipe_id] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    assert get_item()['available']
    identity['fixed'] = 'changed'
    assert not get_item()['available']
    assert provider_registry.load_provider(provider.PROVIDER) is provider


def test_invalid_task_robot_or_mode_fails_before_native_import(monkeypatch):
    recipe = dict(id=assets.MODES[MODE]['recipe_id'], task_id='AnymalC-Reach-v1', robot_id='anymal_c',
        method='POLICY_ROLLOUT', backend_id='sapien', provider=provider.PROVIDER, control_mode=MODE)
    original_import = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding imported native runtime')
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded)
    for field, bad in [('robot_id', 'anymal-c'), ('robot_id', 'unitree_go2_simplified_locomotion'),
                       ('control_mode', 'pd_joint_pos'), ('task_id', 'AnymalC-Spin-v1'), ('id', 'unpublished')]:
        with pytest.raises(ValueError, match='binding'):
            provider.generate(dict(recipe={**recipe, field: bad}, request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation34', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent35(tmp_path, monkeypatch, damage):
    mode = MODE
    body = b'AnymalC-Reach synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((12, 35), dtype=np.float32))}
    if damage == 'observation34':
        weights['actor.weight'] = Tensor(np.zeros((12, 34), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unknown'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((12, 35), dtype=np.float64))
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
    assert calls == [(35, 12, 'cpu')]
    checkpoint.write_bytes(b'x' * len(body))
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy(binding, object())


def test_original_body_controller_uses_current_qpos_delta_and_native_gravity():
    def config(joint_names, lower, upper, stiffness, damping, force_limit, **kwargs):
        return NS(joint_names=joint_names, lower=lower, upper=upper, stiffness=stiffness,
            damping=damping, force_limit=force_limit, use_target=False, interpolate=False, **kwargs)
    methods = source_methods('agents/robots/anymal/anymal_c.py', 'ANYmalC',
        ['_controller_configs', '_after_init'], {'PDJointPosControllerConfig': config})
    root = NS(disable_gravity=False)
    links = [root, NS(disable_gravity=False), NS(disable_gravity=False)]
    agent = NS(joint_names=JOINTS, robot=NS(links=links))
    modes = methods['_controller_configs'](agent)
    cfg = modes[MODE]['body']
    assert list(modes[MODE]) == ['body', 'balance_passive_force']
    assert modes[MODE]['balance_passive_force'] is False
    assert (cfg.lower, cfg.upper, cfg.stiffness, cfg.damping, cfg.force_limit) == (-.225, .225, 80., 2., 100)
    assert cfg.joint_names == JOINTS and cfg.use_delta and cfg.normalize_action
    methods['_after_init'](agent)
    assert not root.disable_gravity and all(link.disable_gravity for link in links[1:])
    methods = source_methods('agents/controllers/pd_joint_pos.py', 'PDJointPosController', ['set_action'], {})
    captured = []
    raw = np.linspace(-3, 4, 12, dtype=np.float32)[None]
    controller = NS(config=cfg, qpos=np.arange(12, dtype=np.float32)[None], _target_qpos=np.full((1, 12), 99),
        _preprocess_action=lambda value: .225 * np.clip(value, -1, 1), set_drive_targets=captured.append)
    methods['set_action'](controller, raw)
    np.testing.assert_allclose(captured[0], controller.qpos + .225 * np.clip(raw, -1, 1))
    assert np.any(np.abs(raw) > 1)  # Source preprocessing never mutates the recorded actor output.


@pytest.mark.parametrize('damage', ['source', 'checkpoint', 'metadata', 'native_source', 'robot', 'sapien_loader'])
def test_changed_official_inputs_fail_before_scene_loading(tmp_path, monkeypatch, damage):
    fixed = assets.MODES[MODE]
    package = tmp_path / 'mani_skill'
    robot = tmp_path / '.runtimes/assets/maniskill/data/robots/anymal_c'
    sapien = tmp_path / 'sapien'
    def bound_file(path, root, fresh):
        if path.name == fixed['checkpoint_name']:
            digest, size, kind = fixed['checkpoint_sha256'], fixed['checkpoint_bytes'], 'checkpoint'
        elif path.name == fixed['metadata_name']:
            digest, size, kind = fixed['metadata_sha256'], fixed['metadata_bytes'], 'metadata'
        elif path.name == 'ppo_fast.py':
            digest, size, kind = assets.SOURCE_SHA256, 1, 'source'
        elif path.is_relative_to(package):
            relative = path.relative_to(package).as_posix()
            digest = {**assets.NATIVE_SHA256, **assets.SCENE_SHA256}[relative]
            size, kind = 1, 'native_source' if relative in assets.NATIVE_SHA256 else 'scene'
        elif path.is_relative_to(robot):
            digest, size, kind = assets.ROBOT_SHA256[path.relative_to(robot).as_posix()], 1, 'robot'
        else:
            digest, size, kind = assets.SAPIEN_SHA256[path.relative_to(sapien).as_posix()], 1, 'sapien_loader'
        return {'path': str(path), 'sha256': '0' * 64 if kind == damage else digest, 'size_bytes': size}
    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match='differs'):
        assets.asset_identity(tmp_path, package / 'assets', MODE, fresh=True)


def test_native_joint_storage_order_is_recorded_and_controller_indices_resolve_by_name(tmp_path):
    native, binding = native_fixture(tmp_path)
    active_names = [leg + '_' + axis for leg in ('LF', 'RF', 'LH', 'RH') for axis in ('HAA', 'HFE', 'KFE')]
    assert active_names != JOINTS
    native.agent.robot.get_active_joints = lambda: [NS(name=name) for name in active_names]
    body = native.agent.controller.controllers['body']
    body.active_joint_indices = np.array([active_names.index(name) for name in JOINTS])
    validate_native(native, binding, MODE)
    description = provider.profile(native, {'initialization_dependencies': {}}, MODE)
    for field in ('qpos', 'qvel'):
        assert description['observation_fields'][field]['joint_order'] == active_names
    for field in description['observation_fields']['policy_state']['fields_in_order'][:2]:
        assert field['joint_order'] == active_names
    assert description['command_fields']['environment_action']['order'] == JOINTS
    observation = np.arange(35, dtype=np.float32)[None]
    np.testing.assert_array_equal(provider.policy_state(observation), observation[0])
    body.active_joint_indices = np.arange(12)
    with pytest.raises(ValueError, match='joint delta controller'):
        validate_native(native, binding, MODE)
    native.agent.robot.get_active_joints = lambda: [NS(name=name) for name in JOINTS[:-1] + [JOINTS[0]]]
    with pytest.raises(ValueError, match='native joints'):
        validate_native(native, binding, MODE)
