"""PushT keeps the official state/action contract and its fixed 100-step horizon."""
import builtins
from contextlib import contextmanager, nullcontext
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog, native_ppo_pusht, provider_registry
from local_platform.generation.native_ppo_pusht import assets, policy
from local_platform.generation.native_ppo_pusht.validation import ARM_JOINTS, validate_native
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.acceptance import admission_evidence_fields

MODES = ('pd_ee_delta_pos', 'pd_ee_delta_pose', 'pd_joint_delta_pos')


@pytest.mark.parametrize('mode,dimension', zip(MODES, (3, 6, 7)))
def test_arm_only_raw_commands_and_complete_success_frame(mode, dimension):
    raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]
    observed = []
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}

    class Env:
        single_action_space = NS(shape=(dimension,))
        control_timestep = .05
        agent = NS(get_proprioception=lambda: {'qpos': np.zeros((1, 7), dtype=np.float32),
                                              'qvel': np.ones((1, 7), dtype=np.float32)})

        @property
        def unwrapped(self):
            return self

        def _get_obs_sensor_data(self):
            return sensor

        def get_state_dict(self):
            return {'actors': {'Tee': np.zeros((1, 13), dtype=np.float32),
                               'goal_Tee': np.ones((1, 13), dtype=np.float32)},
                    'articulations': {'panda_stick': np.zeros((1, 27), dtype=np.float32)}}

        def reset(self, *, seed):
            return np.zeros((1, 31), dtype=np.float32), {'success': False}

        def step(self, command):
            observed.append(command.copy())
            return np.ones((1, 31), dtype=np.float32), 1., False, True, {
                'success': True, 'is_robot_static': False, 'is_grasped': False, 'ee_returned': False}

    buffer = EpisodeBuffer(max_steps=100, max_bytes=10000, deadline=float('inf'))
    recorder = native_ppo_pusht.RawPolicyRecordingEnv(Env(), buffer, 42, capture=native_ppo_pusht.capture)
    recorder.reset(seed=42)
    with pytest.raises(CandidateStop) as stopped:
        recorder.step(native_ppo_pusht.raw_command(raw, mode))
    assert stopped.value.success and stopped.value.reason == 'native_success'
    np.testing.assert_array_equal(observed[0], raw[0])
    data = buffer.finish()
    np.testing.assert_array_equal(data['command__environment_action'], raw)
    assert data['obs__policy_state'].shape == (2, 31)
    assert data['obs__qpos'].shape == data['obs__qvel'].shape == (2, 7)
    assert data['obs__rgb_base_camera'].shape == (2, 2, 2, 3)
    assert data['state__articulations_panda_stick'].shape == (2, 27)
    assert data['state__actors_Tee'].shape == data['state__actors_goal_Tee'].shape == (2, 13)
    assert buffer.terminated == [True] and buffer.truncated == [False]
    with pytest.raises(CandidateStop, match='episode_already_completed'):
        recorder.step(native_ppo_pusht.raw_command(raw, mode))
    assert len(observed) == 1
    for invalid in (raw.astype(np.float64), raw[0], np.full_like(raw, np.inf),
                    np.zeros((1, dimension + 1), dtype=np.float32)):
        with pytest.raises(ValueError):
            native_ppo_pusht.raw_command(invalid, mode)
    description = native_ppo_pusht.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
    assert description['robot_id'] == 'panda_stick'
    fields = description['observation_fields']['policy_state']['fields_in_order']
    assert [(x['field'], x['offset_start'], x['offset_stop_exclusive']) for x in fields] == [
        ('agent.qpos', 0, 7), ('agent.qvel', 7, 14), ('extra.tcp_pose', 14, 21),
        ('extra.goal_pos', 21, 24), ('extra.obj_pose', 24, 31)]
    command = description['command_fields']['environment_action']
    assert len(command.get('joint_order', command.get('order'))) == dimension
    assert not command['recording_clipping'] and 'gripper_mapping' not in command
    assert '100' in description['end_condition']
    assert 'pseudo_render_intersection() >= 0.90' in description['native_success_definition']
    if mode == 'pd_ee_delta_pose':
        assert 'rot_lower=-0.1' in command['rotation_mapping']


def native_fixture(mode, tmp_path):
    fixed = assets.MODES[mode]
    urdf = tmp_path / 'panda_stick.urdf'
    config = NS(joint_names=ARM_JOINTS, use_delta=True, use_target=False, interpolate=False,
        normalize_action=True, drive_mode='force', stiffness=1000, damping=100, force_limit=100,
        friction=0., lower=-.1, upper=.1, pos_lower=-.1, pos_upper=.1, rot_lower=-.1, rot_upper=.1,
        frame=fixed.get('frame'), root_link_name=None, ee_link='panda_hand_tcp', urdf_path=urdf,
        delta_solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0})
    arm = type(fixed['controller_class'], (), {})()
    arm.config, arm.kinematics = config, NS(use_gpu_ik=True)
    dimension = fixed['action_dimension']
    agent = NS(uid='panda_stick', arm_joint_names=ARM_JOINTS, ee_link_name='panda_hand_tcp', urdf_path=urdf,
        robot=NS(get_active_joints=lambda: [NS(name=name) for name in ARM_JOINTS]),
        controller=NS(controllers={'arm': arm}, action_mapping={'arm': (0, dimension)}))
    native = NS(agent=agent, control_mode=mode, obs_mode='state', gpu_sim_enabled=True, num_envs=1,
        single_action_space=NS(shape=(dimension,), dtype=np.float32, low=-np.ones(dimension), high=np.ones(dimension)))
    return native, {'urdf_path': str(urdf)}


@pytest.mark.parametrize('mode', MODES)
def test_actual_pandastick_contract_rejects_fingers_extra_actions_and_controller_drift(tmp_path, mode):
    native, binding = native_fixture(mode, tmp_path)
    validate_native(native, binding, mode)
    changes = [
        lambda n: setattr(n.agent, 'uid', 'panda'),
        lambda n: setattr(n.agent.robot, 'get_active_joints',
                          lambda: [NS(name=name) for name in ARM_JOINTS + ['panda_finger_joint1']]),
        lambda n: n.agent.controller.controllers.update(gripper=object()),
        lambda n: n.agent.controller.action_mapping.update(arm=(0, 8)),
        lambda n: setattr(n.agent.controller.controllers['arm'].config, 'use_target', True),
        lambda n: setattr(n.agent.controller.controllers['arm'].config, 'normalize_action', False),
        lambda n: setattr(n.agent.controller.controllers['arm'].config, 'force_limit', 1000),
        lambda n: setattr(n.single_action_space, 'high', np.ones(assets.MODES[mode]['action_dimension']) * 2),
    ]
    if mode == 'pd_joint_delta_pos':
        changes.append(lambda n: setattr(n.agent.controller.controllers['arm'].config, 'upper', .2))
    else:
        changes.extend([
            lambda n: setattr(n.agent.controller.controllers['arm'].config, 'frame', 'body_translation'),
            lambda n: setattr(n.agent.controller.controllers['arm'].kinematics, 'use_gpu_ik', False)])
    if mode == 'pd_ee_delta_pose':
        changes.append(lambda n: setattr(n.agent.controller.controllers['arm'].config, 'rot_lower', .1))
    for change in changes:
        native, binding = native_fixture(mode, tmp_path)
        change(native)
        with pytest.raises(ValueError):
            validate_native(native, binding, mode)


def test_capture_preserves_native_state31_and_rgb_without_reordering(monkeypatch):
    state = np.arange(31, dtype=np.float32)[None, :]
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))

    def frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}

    monkeypatch.setattr(native_ppo_pusht, 'observation_frame', frame)
    recorded = native_ppo_pusht.capture(env, state)
    np.testing.assert_array_equal(recorded['obs__policy_state'], state[0])
    assert not np.shares_memory(recorded['obs__policy_state'], state)
    assert recorded['obs__rgb_base_camera'].shape == (2, 2, 3)
    state[:] = -1
    assert recorded['obs__policy_state'][30] == 30
    for invalid in (np.zeros((1, 54), dtype=np.float32), np.zeros((1, 35), dtype=np.float32),
                    np.zeros(31, dtype=np.float32), np.zeros((2, 31), dtype=np.float32),
                    np.zeros((1, 31), dtype=np.float64), np.full((1, 31), np.nan, dtype=np.float32)):
        with pytest.raises(ValueError):
            native_ppo_pusht.policy_state(invalid)


@pytest.mark.parametrize('foreign_initialization', [False, True])
@pytest.mark.parametrize('mode', ['pd_joint_delta_pos', 'pd_ee_delta_pos'])
def test_generate_can_reach_native_success_at_step100_without_task_mutation(monkeypatch, tmp_path, foreign_initialization, mode):
    """Exercise the generation loop with an inert fake native module, without simulation."""
    from local_platform.runners import maniskill
    runtime = tmp_path / 'runtime'
    package = tmp_path / 'mani_skill'
    asset_root = runtime / '.runtimes/assets/maniskill'
    monkeypatch.setenv('MS_ASSET_DIR', str(asset_root))
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path / 'matplotlib'))
    binding = dict(package_root=str(package), runtime_root=str(runtime), source={'sha256': 'source-fixture'},
                   checkpoint={'sha256': 'checkpoint-fixture'}, metadata={'sha256': 'metadata-fixture'},
                   ik_dependencies={key: {'module_root': str(tmp_path / key), 'version': 'fixture'}
                                    for key in ['pytorch-kinematics', 'lxml']},
                   position_controller={'revision': 'fixture'},
                   initialization_dependencies={'transforms3d': {'module_root': str(tmp_path / 'transforms3d')}})
    dimension = assets.MODES[mode]['action_dimension']
    raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]
    observed = {}

    class Env:
        single_action_space = NS(shape=(dimension,))
        control_timestep = .05
        control_freq = 20
        sim_freq = 100
        device = 'fixture-device'
        steps = 0
        closed = False
        reset_done = False

        @property
        def unwrapped(self):
            return self

        def reset(self, *, seed):
            assert seed == 42
            self.reset_done = True
            return np.zeros((1, 31), dtype=np.float32), {'success': False}

        def step(self, command):
            np.testing.assert_array_equal(command, raw[0])
            self.steps += 1
            return np.full((1, 31), self.steps, dtype=np.float32), .25, False, self.steps == 100, {
                'success': self.steps == 100, 'is_robot_static': False, 'is_grasped': False}

        def close(self):
            self.closed = True

    env = Env()

    def make(task, **kwargs):
        observed.update(task=task, **kwargs)
        return env

    download = NS(prompt_yes_no=object())
    original_prompt = download.prompt_yes_no
    torch = NS(cuda=NS(is_available=lambda: True), set_num_threads=lambda _: None, no_grad=nullcontext)
    transforms = NS(__file__=str(tmp_path / 'transforms3d/__init__.py'),
        euler=NS(__file__=str(tmp_path / ('foreign/euler.py' if foreign_initialization else 'transforms3d/euler.py'))),
        quaternions=NS(__file__=str(tmp_path / 'transforms3d/quaternions.py')))
    modules = {'transforms3d': transforms, 'gymnasium': NS(make=make), 'torch': torch, 'mani_skill.envs': NS(),
               'pytorch_kinematics': NS(__file__=str(tmp_path / 'pytorch-kinematics/__init__.py')),
               'lxml': NS(etree=NS(__file__=str(tmp_path / 'lxml/etree.so'))),
               'mani_skill.utils': NS(download_asset=download),
               'mani_skill.utils.registration': NS(REGISTERED_ENVS={'PushT-v1': object()})}
    original_import = builtins.__import__

    def fake_native(name, *args, **kwargs):
        return modules[name] if name in modules else original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fake_native)
    monkeypatch.setattr(native_ppo_pusht.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(native_ppo_pusht.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(native_ppo_pusht, '_runtime_paths', lambda _: (asset_root, tmp_path))
    monkeypatch.setattr(native_ppo_pusht, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(native_ppo_pusht, 'validate_native', lambda *args: None)
    sentinel = object()
    monkeypatch.setattr(native_ppo_pusht, 'load_compute_ik', lambda bound, actual_torch: sentinel)
    controller_events = []

    @contextmanager
    def bind_after_reset(native, bound, actual_torch, method):
        assert native is env and env.reset_done and env.steps == 0
        assert bound is binding['position_controller'] and method is sentinel
        controller_events.append('bound_after_reset')
        try:
            yield
        finally:
            controller_events.append('restored')

    monkeypatch.setattr(native_ppo_pusht, 'bind_position_ik', bind_after_reset)
    monkeypatch.setattr(native_ppo_pusht, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(native_ppo_pusht, 'capture', lambda env, obs: {'obs__policy_state': native_ppo_pusht.policy_state(obs)})
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(native_ppo_pusht, 'generation_loop',
                        lambda spec, output, emit, candidate, **kwargs: candidate(0, 42, float('inf'), 1000000))
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PushT-v1', robot_id='panda_stick',
                  method='POLICY_ROLLOUT', backend_id='sapien', provider=native_ppo_pusht.PROVIDER, control_mode=mode)
    spec = dict(recipe=recipe, request={'max_steps': 150}, execution={'ppo_pusht_native_assets': binding})
    if foreign_initialization:
        with pytest.raises(ValueError, match='initialization dependency from a different source'):
            native_ppo_pusht.generate(spec, tmp_path, None)
        assert not observed and env.steps == 0
        return
    data, profile, quality, provenance = native_ppo_pusht.generate(spec, tmp_path, None)
    assert env.steps == 100 and env.closed
    assert observed['task'] == 'PushT-v1' and observed['max_episode_steps'] == 100
    assert observed['reward_mode'] == 'normalized_dense' and observed['num_envs'] == 1
    assert observed['sim_backend'] == 'physx_cuda' and observed['robot_uids'] == 'panda_stick'
    assert data['obs__policy_state'].shape == (101, 31)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 100, axis=0))
    assert quality['native_success'] and provenance['horizon'] == 100 and provenance['policy_state_dimension'] == 31
    assert download.prompt_yes_no is original_prompt
    assert controller_events == (['bound_after_reset', 'restored'] if mode == 'pd_ee_delta_pos' else [])
    if mode == 'pd_ee_delta_pos':
        assert provenance['position_controller'] is binding['position_controller']
        assert 'not a complete historical runtime' in provenance['compatibility_scope']


def test_wrong_task_robot_recipe_rejected_before_native_import(monkeypatch):
    mode = MODES[0]
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PushT-v1', robot_id='panda_stick',
                  provider=native_ppo_pusht.PROVIDER, method='POLICY_ROLLOUT', backend_id='sapien', control_mode=mode)
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding attempted native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    for key, value in [('task_id', 'PokeCube-v1'), ('robot_id', 'fetch'), ('control_mode', 'pd_ee_pose'),
                       ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1'),
                       ('id', 'maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pos.v1')]:
        with pytest.raises(ValueError, match='binding'):
            native_ppo_pusht.generate(dict(recipe=dict(recipe, **{key: value}), request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation42', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent31(tmp_path, monkeypatch, damage):
    mode = 'pd_ee_delta_pose'
    body = b'PushT synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((6, 31), dtype=np.float32))}
    if damage == 'observation42':
        weights['actor.weight'] = Tensor(np.zeros((6, 42), dtype=np.float32))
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
    assert calls == [(31, 6, 'cpu')]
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
            if path.name == 'push_t.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match={'source': 'source/checkpoint', 'checkpoint': 'source/checkpoint',
                                          'metadata': 'official metadata', 'native_source': 'native source'}[damage]):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


def test_only_three_published_recipes_require_matching_current_identity_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    identities = {mode: {'model_metadata_native': 'pusht31', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    assert set(assets.MODES) == set(MODES)
    ids = [assets.MODES[mode]['recipe_id'] for mode in MODES]
    get_items = lambda: catalog.get_catalog(recipe_ids=ids)['items']
    items = get_items()
    assert len(items) == 3 and all(not item['available'] for item in items)
    assert all(item['task_id'] == 'PushT-v1' and item['provider'] == native_ppo_pusht.PROVIDER for item in items)
    first = items[0]
    evidence[first['id']] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    admitted = get_items()
    assert [item['id'] for item in admitted if item['available']] == [first['id']]
    assert next(item for item in admitted if item['id'] == first['id'])['validation_status'] == 'validated_partial'
    identities[first['control_mode']]['model_metadata_native'] = 'changed'
    assert all(not item['available'] for item in get_items())
    assert provider_registry.load_provider(native_ppo_pusht.PROVIDER) is native_ppo_pusht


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
