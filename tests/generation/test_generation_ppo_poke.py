"""PokeCube policy state, publication bindings and separate admission."""
import builtins
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import ppo_assets
from local_platform.generation import catalog, native_ppo_poke, provider_registry
from local_platform.generation.native_ppo_poke import assets, policy
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory
from local_platform.generation.native import CandidateStop
from local_platform.generation.acceptance import admission_evidence_fields
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

MODES = ('pd_ee_delta_pos', 'pd_ee_delta_pose', 'pd_joint_delta_pos')


def test_capture_keeps_native_54_state_order_separate_from_rgb(monkeypatch):
    state = np.arange(54, dtype=np.float32)[None, :]
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))
    calls = []

    def capture_frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        calls.append(obs)
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}

    monkeypatch.setattr(native_ppo_poke, 'observation_frame', capture_frame)
    frame = native_ppo_poke.capture(env, state)
    np.testing.assert_array_equal(frame['obs__policy_state'], np.arange(54, dtype=np.float32))
    assert frame['obs__policy_state'].dtype == np.float32
    assert not np.shares_memory(frame['obs__policy_state'], state)
    assert len(calls) == 1 and frame['obs__rgb_base_camera'].shape == (2, 2, 3)
    state[:] = -1
    assert frame['obs__policy_state'][18] == 18 and frame['obs__policy_state'][53] == 53


@pytest.mark.parametrize('observation', [
    np.zeros((1, 35), dtype=np.float32), np.zeros((1, 42), dtype=np.float32),
    np.zeros(54, dtype=np.float32), np.zeros((2, 54), dtype=np.float32),
    np.zeros((1, 54), dtype=np.float64), np.full((1, 54), np.nan, dtype=np.float32),
], ids=['push_pull_state', 'pick_state', 'unbatched', 'multiple_envs', 'wrong_dtype', 'nonfinite'])
def test_other_task_or_invalid_state_cannot_be_used_for_pokecube_policy(observation):
    with pytest.raises(ValueError):
        native_ppo_poke.policy_state(observation)


@pytest.mark.parametrize('mode,dimension', [
    ('pd_ee_delta_pos', 4), ('pd_ee_delta_pose', 7), ('pd_joint_delta_pos', 8),
])
def test_three_modes_preserve_raw_actions_and_describe_pokecube_state_and_success(mode, dimension):
    action = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]
    original = action.copy()
    command = native_ppo_poke.raw_command(action, mode)
    assert assets.MODES[mode]['action_dimension'] == dimension
    assert command.shape == (dimension,) and command.dtype == np.float32
    np.testing.assert_array_equal(command, original[0])
    np.testing.assert_array_equal(action, original)
    assert not np.shares_memory(command, action)

    profile = native_ppo_poke.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
    assert profile['task_id'] == 'PokeCube-v1' and profile['control_mode'] == mode
    state = profile['observation_fields']['policy_state']
    assert state['dimension'] == 54 and state['dtype'] == 'float32'
    assert [(row['field'], row['offset_start'], row['offset_stop_exclusive']) for row in state['fields_in_order']] == [
        ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
        ('extra.cube_pose', 25, 32), ('extra.peg_pose', 32, 39), ('extra.goal_pos', 39, 42),
        ('extra.tcp_to_peg_pos', 42, 45), ('extra.peg_to_cube_pos', 45, 48),
        ('extra.cube_to_goal_pos', 48, 51), ('extra.peghead_to_cube_pos', 51, 54)]
    success = profile['native_success_definition'].lower()
    assert 'xy' in success and 'goal_radius=0.05' in success and 'agent.is_static(0.2)' in success
    assert 'not additional success conditions' in success
    notes = state['field_notes']
    assert notes['extra.goal_pos'] == 'official self.peg.pose.p; this field contains the peg position'
    assert notes['extra.cube_to_goal_pos'] == 'self.goal_region.pose.p - self.cube.pose.p'
    assert notes['extra.peghead_to_cube_pos'].startswith('(self.peg.pose.p + [0.12, 0, 0]) - self.cube.pose.p;')
    assert 'without rotation' in notes['extra.peghead_to_cube_pos']
    assert '54D' in profile['state_fields_scope'] and '42' not in profile['state_fields_scope']
    recorded = profile['command_fields']['environment_action']
    assert recorded['raw_actor_output_may_exceed_declared_box'] and not recorded['recording_clipping']
    assert profile['official_demonstration_commit'] == assets.MODES[mode]['official_demonstration_commit']


@pytest.mark.parametrize('field,value', [
    ('task_id', 'PushCube-v1'),
    ('task_id', 'PickCube-v1'),
    ('task_id', 'PullCube-v1'),
    ('robot_id', 'fetch'),
    ('control_mode', 'pd_joint_pos'),
    ('provider', 'maniskill_official_ppo_pull'),
    ('id', 'maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pos.v1'),
    ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1'),
])
def test_other_task_or_recipe_is_rejected_before_native_import(field, value, monkeypatch):
    mode = 'pd_ee_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PokeCube-v1',
                  provider=native_ppo_poke.PROVIDER, robot_id='panda', method='POLICY_ROLLOUT',
                  control_mode=mode, backend_id='sapien')
    recipe[field] = value
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium', 'pytorch_kinematics'}:
            pytest.fail('An invalid PokeCube binding attempted a native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    with pytest.raises(ValueError, match='binding'):
        native_ppo_poke.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


@pytest.mark.parametrize('mode', MODES)
def test_changed_checkpoint_is_rejected_before_deserialization(tmp_path, monkeypatch, mode):
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(b'changed PokeCube checkpoint')
    monkeypatch.setitem(assets.MODES, mode, dict(assets.MODES[mode], checkpoint_bytes=checkpoint.stat().st_size))
    # No source or usable torch object: the mode-bound digest must reject first.
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy({'control_mode': mode, 'checkpoint': {'path': str(checkpoint)}}, object())


@pytest.mark.parametrize('mode', MODES)
def test_other_task_metadata_is_rejected_before_native_assets(tmp_path, monkeypatch, mode):
    fixed = dict(assets.MODES[mode])
    source = tmp_path / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / ppo_assets.SOURCE_RELATIVE
    source.parent.mkdir(parents=True)
    source.write_bytes(b'# fixed official source fixture')
    model_root = tmp_path / '.models/maniskill-ppo' / assets.REVISION / 'PokeCube-v1'
    model_root.mkdir(parents=True)
    model = model_root / fixed['checkpoint_name']
    model.write_bytes(b'fixed PokeCube model fixture')
    original = b'{"task":"PokeCube-v1"}'
    changed = b'{"task":"PushCube-v1"}'
    assert len(changed) == len(original)
    (model_root / fixed['metadata_name']).write_bytes(changed)
    monkeypatch.setattr(assets, 'SOURCE_SHA256', hashlib.sha256(source.read_bytes()).hexdigest())
    fixed.update(checkpoint_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
                 checkpoint_bytes=model.stat().st_size,
                 metadata_sha256=hashlib.sha256(original).hexdigest(), metadata_bytes=len(original))
    monkeypatch.setitem(assets.MODES, mode, fixed)
    # Native assets are deliberately absent: metadata identity must reject first.
    with pytest.raises(ValueError, match='official metadata'):
        assets.asset_identity(tmp_path, tmp_path / 'mani_skill/assets', mode, fresh=True)


def test_three_poke_recipes_are_unavailable_without_matching_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    identities = {mode: {'fixture_identity': 'pokecube-model-metadata-native', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    recipe_ids = ['maniskill.PokeCube-v1.panda.ppo.' + mode + '.v1' for mode in MODES]
    result = catalog.get_catalog(recipe_ids=recipe_ids)
    assert len(result['items']) == 3 and {row['id'] for row in result['items']} == set(recipe_ids)
    for item in result['items']:
        assert (item['task_id'], item['robot_id'], item['method'], item['provider'], item['backend_id']) == (
            'PokeCube-v1', 'panda', 'POLICY_ROLLOUT', 'maniskill_official_ppo_poke', 'sapien')
        assert item['execution']['ppo_poke_native_assets'] == identities[item['control_mode']]
        assert not item['available'] and item['validation_evidence'] is None
    coverage = next(row for row in result['coverage'] if row['benchmark_id'] == 'maniskill')
    assert coverage['implemented_policy_tasks'] == 1 and coverage['validated_policy_tasks'] == 0
    assert provider_registry.load_provider(native_ppo_poke.PROVIDER) is native_ppo_poke


def test_all_previous_official_planner_and_ppo_provider_identities_are_retired_after_layout_migration():
    expected = {
        'maniskill_motionplanning': '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0',
        'maniskill_so100_motionplanning': 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24',
        'maniskill_xarm6_motionplanning': 'f40d4caf30cd5264f6364bb18395c2480d1de7158c257cd05fff92d386140097',
        'maniskill_official_ppo_pull': 'd2bba8876db53aa59cfed3a853fe0f0267baaa2252c8696767448e0119414ed7',
        'maniskill_official_ppo': '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad',
        'maniskill_official_ppo_ee': 'f8b7a0b369b8895f88d2adcbc6a9ea7477f586836fc6d299c12c41217826b5db',
        'maniskill_official_ppo_push': '3df50ac4e361e11e5f4bdecaccf91a69133a67374576d121d794f52c81c5b6ac',
    }
    assert {name: retired_provider_identity(name) for name in expected} == expected


@pytest.mark.parametrize('mode', MODES)
def test_actor_output_reaches_native_step_and_complete_state_without_clipping(mode):
    dimension = assets.MODES[mode]['action_dimension']
    raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]

    class NativeEnv:
        def __init__(self):
            self.single_action_space = NS(shape=(dimension,))
            self.control_timestep = .05
            self.received = []

        @property
        def unwrapped(self):
            return self

        def reset(self, *, seed):
            assert seed == 42
            return np.zeros((1, 54), dtype=np.float32), {'success': False}

        def step(self, command):
            self.received.append(command.copy())
            # Official success remains sufficient even with reward-only fields false.
            return np.ones((1, 54), dtype=np.float32), 1., False, True, {
                'success': True, 'is_peg_grasped': False, 'is_peg_cube_fit': False}

    env = NativeEnv()
    buffer = ManiSkillTrajectory(max_steps=50, max_bytes=4096, deadline=float('inf'))
    recorder = native_ppo_poke.RawPolicyRecordingEnv(env, buffer, seed=42,
        capture=lambda env, obs: {'obs__policy_state': native_ppo_poke.policy_state(obs)})
    recorder.reset(seed=42)
    recorder.step(native_ppo_poke.raw_command(raw, mode))
    assert recorder.success
    np.testing.assert_array_equal(env.received[0], raw[0])
    recorded = buffer.finish()
    np.testing.assert_array_equal(recorded['command__environment_action'], raw)
    assert recorded['obs__policy_state'].shape == (2, 54)
    assert recorded['command__environment_action'].dtype == np.float32
    np.testing.assert_array_equal(recorded['sim_time_ns'], [0, 50_000_000])
    assert not buffer.frames[-1]['state__native_terminated'] and buffer.frames[-1]['state__native_truncated']
    with pytest.raises(CandidateStop, match='episode_already_completed'):
        recorder.step(native_ppo_poke.raw_command(raw, mode))
    assert len(env.received) == 1


@pytest.mark.parametrize('action,mode', [
    (np.zeros((1, 7), dtype=np.float64), 'pd_ee_delta_pose'),
    (np.full((1, 7), np.inf, dtype=np.float32), 'pd_ee_delta_pose'),
    (np.zeros(7, dtype=np.float32), 'pd_ee_delta_pose'),
    (np.zeros((1, 4), dtype=np.float32), 'pd_ee_delta_pose'),
    (np.zeros((1, 8), dtype=np.float32), 'pd_joint_pos'),
], ids=['wrong_dtype', 'nonfinite', 'unbatched', 'wrong_dimension', 'wrong_controller'])
def test_invalid_raw_actor_output_fails_closed(action, mode):
    with pytest.raises(ValueError):
        native_ppo_poke.raw_command(action, mode)


@pytest.mark.parametrize('name', [
    'envs/tasks/tabletop/poke_cube.py',
    'utils/building/actors/common.py',
    'utils/building/actor_builder.py',
    'envs/utils/randomization/pose.py',
    'utils/geometry/rotation_conversions.py',
])
def test_task_geometry_randomization_and_rotation_changes_invalidate_binding(name, tmp_path, monkeypatch):
    mode = 'pd_joint_delta_pos'
    fixed = assets.MODES[mode]
    assert name in assets.NATIVE_SHA256
    package = tmp_path / 'mani_skill'

    def bound_file(path, root, fresh):
        if path.name == fixed['checkpoint_name']:
            digest, size = fixed['checkpoint_sha256'], fixed['checkpoint_bytes']
        elif path.name == fixed['metadata_name']:
            digest, size = fixed['metadata_sha256'], fixed['metadata_bytes']
        elif path.name == 'ppo_fast.py':
            digest, size = assets.SOURCE_SHA256, 1
        else:
            relative = path.relative_to(package).as_posix()
            digest, size = assets.NATIVE_SHA256[relative], 1
            if relative == name:
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match='native source'):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


@pytest.fixture
def poke_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    identities = {mode: {'model_metadata_native': 'poke54', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    ids = [assets.MODES[mode]['recipe_id'] for mode in MODES]
    return lambda: catalog.get_catalog(recipe_ids=ids)['items'], evidence, identities


@pytest.mark.parametrize('count', range(1, 11))
def test_matching_positive_evidence_admits_only_its_exact_controller(poke_catalog, count):
    get_items, evidence, identities = poke_catalog
    first = get_items()[0]
    evidence[first['id']] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=count,
        **admission_evidence_fields(count, 10, shortfall_reason='candidate_budget'))
    items = get_items()
    accepted = next(item for item in items if item['id'] == first['id'])
    assert accepted['available'] and accepted['validation_status'] == ('validated_partial' if count < 10 else 'validated')
    assert accepted['validation_target_episodes'] == 10 and accepted['validation_accepted_episodes'] == count
    assert all(not item['available'] for item in items if item['id'] != first['id'])
    identities[first['control_mode']]['model_metadata_native'] = 'changed'
    assert all(not item['available'] for item in get_items())


@pytest.mark.parametrize('count,status', [(0, 'accepted_partial'), (0, 'passed'), (1, 'failed'), (1, 'error')])
def test_zero_success_or_error_evidence_cannot_admit_pokecube(poke_catalog, count, status):
    get_items, evidence, _ = poke_catalog
    first = get_items()[0]
    value = dict(identity_sha256=first['identity_sha256'], accepted_episodes=count,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    value['status'] = status
    evidence[first['id']] = value
    assert all(not item['available'] for item in get_items())


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('damage', [None, 'observation42', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_loader_requires_exact_54d_agent_tensor_schema(tmp_path, monkeypatch, mode, damage):
    body = b'PokeCube tensor-only checkpoint fixture'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    dimension = fixed['action_dimension']
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data = data
            self.shape = data.shape
            self.dtype = data.dtype

    weights = {'actor.weight': Tensor(np.zeros((dimension, 54), dtype=np.float32))}
    if damage == 'observation42':
        weights['actor.weight'] = Tensor(np.zeros((dimension, 42), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unrecognized.weight'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((dimension, 54), dtype=np.float64))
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

    def agent_class(source, actual_torch):
        assert source == '/fixed/official/ppo_fast.py' and actual_torch is torch
        return Agent

    monkeypatch.setattr(policy, 'load_agent_class', agent_class)
    binding = {'control_mode': mode, 'checkpoint': {'path': str(checkpoint)},
               'source': {'path': '/fixed/official/ppo_fast.py'}}
    if damage:
        with pytest.raises(ValueError, match='tensor schema or finite values'):
            policy.load_policy(binding, torch)
    else:
        loaded = policy.load_policy(binding, torch)
        assert loaded.loaded and loaded.evaluation and loaded.grad_enabled is False
    assert calls == [(54, dimension, 'cpu')]
