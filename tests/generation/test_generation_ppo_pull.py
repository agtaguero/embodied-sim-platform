"""PullCube policy state, publication bindings and separate admission."""
import builtins
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import ppo_assets
from local_platform.generation import catalog, native_ppo_pull, provider_registry
from local_platform.generation.native_ppo_pull import assets, policy
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

MODES = ('pd_ee_delta_pos', 'pd_ee_delta_pose', 'pd_joint_delta_pos')


def test_capture_keeps_native_35_state_order_separate_from_rgb(monkeypatch):
    state = np.arange(35, dtype=np.float32)[None, :]
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))
    calls = []

    def capture_frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        calls.append(obs)
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}

    monkeypatch.setattr(native_ppo_pull, 'observation_frame', capture_frame)
    frame = native_ppo_pull.capture(env, state)
    np.testing.assert_array_equal(frame['obs__policy_state'], np.arange(35, dtype=np.float32))
    assert frame['obs__policy_state'].dtype == np.float32
    assert not np.shares_memory(frame['obs__policy_state'], state)
    assert len(calls) == 1 and frame['obs__rgb_base_camera'].shape == (2, 2, 3)
    state[:] = -1
    assert frame['obs__policy_state'][18] == 18 and frame['obs__policy_state'][34] == 34


def test_pickcube_42_state_cannot_be_used_for_pullcube_policy():
    with pytest.raises(ValueError):
        native_ppo_pull.policy_state(np.zeros((1, 42), dtype=np.float32))


@pytest.mark.parametrize('mode,dimension', [
    ('pd_ee_delta_pos', 4), ('pd_ee_delta_pose', 7), ('pd_joint_delta_pos', 8),
])
def test_three_modes_preserve_raw_actions_and_describe_pullcube_state_and_success(mode, dimension):
    action = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]
    original = action.copy()
    command = native_ppo_pull.raw_command(action, mode)
    assert assets.MODES[mode]['action_dimension'] == dimension
    assert command.shape == (dimension,) and command.dtype == np.float32
    np.testing.assert_array_equal(command, original[0])
    np.testing.assert_array_equal(action, original)
    assert not np.shares_memory(command, action)

    profile = native_ppo_pull.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
    assert profile['task_id'] == 'PullCube-v1' and profile['control_mode'] == mode
    state = profile['observation_fields']['policy_state']
    assert state['dimension'] == 35 and state['dtype'] == 'float32'
    assert [(row['field'], row['offset_start'], row['offset_stop_exclusive']) for row in state['fields_in_order']] == [
        ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
        ('extra.goal_pos', 25, 28), ('extra.obj_pose', 28, 35)]
    success = profile['native_success_definition'].lower()
    assert 'xy' in success and 'no height' in success
    assert '35D' in profile['state_fields_scope'] and '42' not in profile['state_fields_scope']
    recorded = profile['command_fields']['environment_action']
    assert recorded['raw_actor_output_may_exceed_declared_box'] and not recorded['recording_clipping']
    assert profile['official_demonstration_commit'] == assets.MODES[mode]['official_demonstration_commit']


@pytest.mark.parametrize('field,value', [
    ('task_id', 'PushCube-v1'),
    ('task_id', 'PickCube-v1'),
    ('id', 'maniskill.PushCube-v1.panda.ppo.pd_ee_delta_pos.v1'),
    ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1'),
], ids=['push_task', 'pick_task', 'push_recipe', 'pick_recipe'])
def test_other_task_or_recipe_is_rejected_before_native_import(field, value, monkeypatch):
    mode = 'pd_ee_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PullCube-v1',
                  provider=native_ppo_pull.PROVIDER, robot_id='panda', method='POLICY_ROLLOUT',
                  control_mode=mode, backend_id='sapien')
    recipe[field] = value
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium', 'pytorch_kinematics'}:
            pytest.fail('An invalid PullCube binding attempted a native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    with pytest.raises(ValueError, match='binding'):
        native_ppo_pull.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


@pytest.mark.parametrize('mode', MODES)
def test_changed_checkpoint_is_rejected_before_deserialization(tmp_path, monkeypatch, mode):
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(b'changed PullCube checkpoint')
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
    model_root = tmp_path / '.models/maniskill-ppo' / assets.REVISION / 'PullCube-v1'
    model_root.mkdir(parents=True)
    model = model_root / fixed['checkpoint_name']
    model.write_bytes(b'fixed PullCube model fixture')
    original = b'{"task":"PullCube-v1"}'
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


def test_three_pull_recipes_are_unavailable_without_matching_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    identities = {mode: {'fixture_identity': 'pullcube-model-metadata-native', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    recipe_ids = ['maniskill.PullCube-v1.panda.ppo.' + mode + '.v1' for mode in MODES]
    result = catalog.get_catalog(recipe_ids=recipe_ids)
    assert len(result['items']) == 3 and {row['id'] for row in result['items']} == set(recipe_ids)
    for item in result['items']:
        assert (item['task_id'], item['robot_id'], item['method'], item['provider'], item['backend_id']) == (
            'PullCube-v1', 'panda', 'POLICY_ROLLOUT', 'maniskill_official_ppo_pull', 'sapien')
        assert item['execution']['ppo_pull_native_assets'] == identities[item['control_mode']]
        assert not item['available'] and item['validation_evidence'] is None
    coverage = next(row for row in result['coverage'] if row['benchmark_id'] == 'maniskill')
    assert coverage['implemented_policy_tasks'] == 1 and coverage['validated_policy_tasks'] == 0
    assert provider_registry.load_provider(native_ppo_pull.PROVIDER) is native_ppo_pull


def test_previous_ppo_provider_identities_are_retired_after_layout_migration():
    expected = {
        'maniskill_official_ppo': '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad',
        'maniskill_official_ppo_ee': 'f8b7a0b369b8895f88d2adcbc6a9ea7477f586836fc6d299c12c41217826b5db',
        'maniskill_official_ppo_push': '3df50ac4e361e11e5f4bdecaccf91a69133a67374576d121d794f52c81c5b6ac',
    }
    assert {name: retired_provider_identity(name) for name in expected} == expected
