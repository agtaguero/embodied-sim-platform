"""PushCube state/control bindings and independent official-policy admission."""
import builtins
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import ppo_assets, ppo_panda, ppo_recording
from local_platform.generation import catalog, native_ppo_push, provider_registry
from local_platform.generation.native_ppo_push import assets, policy
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


def test_capture_preserves_native_35_state_and_separate_sensor_observation(monkeypatch):
    state = np.arange(35, dtype=np.float32).reshape(1, 35)
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    calls = []
    native = NS(_get_obs_sensor_data=lambda: sensor)
    env = NS(unwrapped=native)
    def capture_frame(actual_env, obs):
        assert actual_env is env and obs == {'sensor_data': sensor}
        calls.append(obs)
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}
    monkeypatch.setattr(native_ppo_push, 'observation_frame', capture_frame)
    frame = native_ppo_push.capture(env, state)
    np.testing.assert_array_equal(frame['obs__policy_state'], np.arange(35, dtype=np.float32))
    assert not np.shares_memory(frame['obs__policy_state'], state)
    assert len(calls) == 1 and frame['obs__rgb_base_camera'].shape == (2, 2, 3)


@pytest.mark.parametrize('state', [
    np.zeros((1, 42), dtype=np.float32), np.zeros(35, dtype=np.float32),
    np.zeros((1, 35), dtype=np.float64), np.full((1, 35), np.nan, dtype=np.float32),
], ids=['pickcube_state', 'unbatched', 'wrong_dtype', 'nonfinite'])
def test_wrong_state_contract_is_rejected(state):
    with pytest.raises(ValueError):
        native_ppo_push.policy_state(state)


@pytest.mark.parametrize('mode,dimension', [('pd_ee_delta_pos', 4), ('pd_ee_delta_pose', 7), ('pd_joint_delta_pos', 8)])
def test_all_three_modes_preserve_raw_actor_values_and_describe_35d_profile(mode, dimension):
    action = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]
    command = native_ppo_push.raw_command(action, mode)
    np.testing.assert_array_equal(command, action[0])
    assert not np.shares_memory(command, action)
    assert native_ppo_push.RawPolicyRecordingEnv is ppo_recording.RawPolicyRecordingEnv
    assert native_ppo_push.validate_joint is ppo_panda.validate_joint
    assert native_ppo_push.validate_ee is ppo_panda.validate_ee
    profile = native_ppo_push.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
    assert profile['control_mode'] == mode
    fields = profile['observation_fields']['policy_state']
    assert fields['dimension'] == 35 and fields['dtype'] == 'float32'
    assert [(row['field'], row['offset_start'], row['offset_stop_exclusive']) for row in fields['fields_in_order']] == [
        ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
        ('extra.goal_pos', 25, 28), ('extra.obj_pose', 28, 35)]
    assert '35D' in profile['state_fields_scope'] and '42' not in profile['state_fields_scope']
    recorded = profile['command_fields']['environment_action']
    assert recorded['raw_actor_output_may_exceed_declared_box'] and not recorded['recording_clipping']
    assert profile['official_demonstration_commit'] == assets.MODES[mode]['official_demonstration_commit']


@pytest.mark.parametrize('action,mode', [
    (np.zeros((1, 7), dtype=np.float32), 'pd_joint_delta_pos'),
    (np.zeros((1, 4), dtype=np.float64), 'pd_ee_delta_pos'),
    (np.full((1, 7), np.inf, dtype=np.float32), 'pd_ee_delta_pose'),
    (np.zeros((1, 8), dtype=np.float32), 'pd_joint_pos'),
])
def test_invalid_raw_action_is_rejected(action, mode):
    with pytest.raises(ValueError):
        native_ppo_push.raw_command(action, mode)


@pytest.mark.parametrize('field,value', [('task_id', 'PickCube-v1'), ('id', 'wrong.recipe'), ('control_mode', 'pd_joint_pos')])
def test_invalid_task_binding_is_rejected_before_native_import(field, value, monkeypatch):
    mode = 'pd_ee_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PushCube-v1', provider=native_ppo_push.PROVIDER,
                  robot_id='panda', method='POLICY_ROLLOUT', control_mode=mode, backend_id='sapien')
    recipe[field] = value
    original = builtins.__import__
    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid task binding attempted a native import: ' + name)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', without_native)
    with pytest.raises(ValueError, match='binding'):
        native_ppo_push.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


@pytest.mark.parametrize('mode', list(assets.MODES))
def test_another_checkpoint_is_rejected_before_deserialization(tmp_path, monkeypatch, mode):
    path = tmp_path / 'model.pt'; path.write_bytes(b'wrong model')
    monkeypatch.setitem(assets.MODES, mode, dict(assets.MODES[mode], checkpoint_bytes=path.stat().st_size))
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy({'control_mode': mode, 'checkpoint': {'path': str(path)}}, object())


@pytest.mark.parametrize('mode', list(assets.MODES))
def test_metadata_mutation_rejected_before_native_assets(tmp_path, monkeypatch, mode):
    fixed = dict(assets.MODES[mode])
    source = tmp_path / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / ppo_assets.SOURCE_RELATIVE
    source.parent.mkdir(parents=True); source.write_bytes(b'# fixed source')
    model_root = tmp_path / '.models/maniskill-ppo' / assets.REVISION / 'PushCube-v1'
    model_root.mkdir(parents=True)
    model = model_root / fixed['checkpoint_name']; model.write_bytes(b'fixed model')
    metadata = model_root / fixed['metadata_name']; metadata.write_bytes(b'{"mode":2}')
    monkeypatch.setattr(assets, 'SOURCE_SHA256', hashlib.sha256(source.read_bytes()).hexdigest())
    fixed.update(checkpoint_sha256=hashlib.sha256(model.read_bytes()).hexdigest(), checkpoint_bytes=model.stat().st_size,
                 metadata_sha256=hashlib.sha256(b'{"mode":1}').hexdigest(), metadata_bytes=10)
    monkeypatch.setitem(assets.MODES, mode, fixed)
    with pytest.raises(ValueError, match='official metadata'):
        assets.asset_identity(tmp_path, tmp_path / 'mani_skill/assets', mode, fresh=True)


def test_changed_pushcube_source_invalidates_frozen_execution(tmp_path, monkeypatch):
    source = tmp_path / 'push_cube.py'; source.write_bytes(b'# original task')
    def identity(runtime, package, mode, *, fresh):
        assert fresh
        return {'runtime_root': str(tmp_path), 'package_root': str(tmp_path / 'mani_skill'),
                'control_mode': mode, 'native_sources': {'push_cube.py': assets._file(source, tmp_path, fresh)}}
    expected = identity(tmp_path, None, 'pd_joint_delta_pos', fresh=True)
    monkeypatch.setattr(assets, 'asset_identity', identity)
    assert assets.verify_assets(expected, 'pd_joint_delta_pos') == expected
    source.write_bytes(b'# changed success predicate')
    with pytest.raises(ValueError, match='native source'):
        assets.verify_assets(expected, 'pd_joint_delta_pos')


def test_three_push_recipes_remain_closed_without_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    identities = {mode: {'fixture_identity': 'pushcube-model-metadata-native', 'mode': mode} for mode in assets.MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    recipe_ids = [row['recipe_id'] for row in assets.MODES.values()]
    result = catalog.get_catalog(recipe_ids=recipe_ids)
    assert len(result['items']) == 3 and {row['id'] for row in result['items']} == set(recipe_ids)
    for row in result['items']:
        assert (row['task_id'], row['robot_id'], row['method'], row['provider']) == (
            'PushCube-v1', 'panda', 'POLICY_ROLLOUT', 'maniskill_official_ppo_push')
        assert row['execution']['ppo_push_native_assets'] == identities[row['control_mode']]
        assert not row['available'] and row['validation_evidence'] is None
    coverage = next(row for row in result['coverage'] if row['benchmark_id'] == 'maniskill')
    assert coverage['implemented_policy_tasks'] == 1 and coverage['validated_policy_tasks'] == 0
    assert provider_registry.load_provider(native_ppo_push.PROVIDER) is native_ppo_push


@pytest.mark.parametrize('provider,digest', [
    ('maniskill_official_ppo', '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad'),
    ('maniskill_official_ppo_ee', 'f8b7a0b369b8895f88d2adcbc6a9ea7477f586836fc6d299c12c41217826b5db'),
])
def test_previous_policy_provider_identity_is_retired_after_layout_migration(provider, digest):
    assert retired_provider_identity(provider) == digest
