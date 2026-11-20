"""Raw official PPO EE actions, recorder fidelity and independent admission."""
import builtins
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import ppo_assets
from local_platform.generation import catalog, native_ppo_ee, provider_registry
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory
from local_platform.generation.native import CandidateStop
from local_platform.generation.native_ppo_ee import assets
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


@pytest.mark.parametrize('mode,values', [
    ('pd_ee_delta_pos', [1.5, -.25, -2, 1.2]),
    ('pd_ee_delta_pose', [1.5, -.25, -2, 2, .5, 0, 1.2]),
])
def test_raw_policy_actions_keep_official_values_and_order(mode, values):
    action = np.array([values], dtype=np.float32)
    original = action.copy()
    command = native_ppo_ee.raw_command(action, mode)
    assert assets.MODES[mode]['action_dimension'] == len(values)
    assert command.shape == (len(values),) and command.dtype == np.float32
    np.testing.assert_array_equal(command, original[0])
    np.testing.assert_array_equal(action, original)
    assert not np.shares_memory(command, action)
    # In pose mode, clipping (2, .5, 0) here would alter native norm projection.
    if mode == 'pd_ee_delta_pose':
        np.testing.assert_array_equal(command[3:6], np.array([2, .5, 0], dtype=np.float32))


@pytest.mark.parametrize('action', [
    np.zeros(7, dtype=np.float32),
    np.zeros((1, 7), dtype=np.float64),
    np.full((1, 7), np.nan, dtype=np.float32),
], ids=['unbatched', 'wrong_dtype', 'nonfinite'])
def test_invalid_raw_policy_action_is_rejected(action):
    with pytest.raises(ValueError):
        native_ppo_ee.raw_command(action, 'pd_ee_delta_pose')


def test_raw_action_rejects_an_unregistered_controller():
    with pytest.raises(ValueError):
        native_ppo_ee.raw_command(np.zeros((1, 8), dtype=np.float32), 'pd_joint_delta_pos')


def test_raw_recording_preserves_native_bounds_commands_and_first_success_frame():
    class NativeEnv:
        def __init__(self):
            self.single_action_space = NS(shape=(7,), low=np.full(7, -1, dtype=np.float32),
                                          high=np.ones(7, dtype=np.float32))
            self.control_timestep = .05
            self.received = []

        @property
        def unwrapped(self):
            return self

        def reset(self, *, seed):
            assert seed == 19
            return np.array([0], dtype=np.float32), {'success': False}

        def step(self, action):
            self.received.append(action.copy())
            # Success on a horizon boundary must retain this frame as success.
            return np.array([1], dtype=np.float32), .5, False, True, {'success': True}

    env = NativeEnv()
    buffer = ManiSkillTrajectory(max_steps=5, max_bytes=4096, deadline=float('inf'))
    recorder = native_ppo_ee.RawPolicyRecordingEnv(
        env, buffer, seed=19, capture=lambda env, obs: {'obs__qpos': obs})
    recorder.reset(seed=19)
    command = np.array([1.5, -.25, -2, 2, .5, 0, 1.2], dtype=np.float32)
    recorder.step(command)
    assert recorder.success
    assert recorder.success and recorder.last_info == {'success': True}
    assert len(env.received) == 1 and env.received[0].dtype == np.float32
    np.testing.assert_array_equal(env.received[0], command)
    np.testing.assert_array_equal(env.single_action_space.low, np.full(7, -1, dtype=np.float32))
    np.testing.assert_array_equal(env.single_action_space.high, np.ones(7, dtype=np.float32))
    assert buffer.steps == 1 and len(buffer.frames) == 2
    assert not buffer.frames[-1]['state__native_terminated'] and buffer.frames[-1]['state__native_truncated']
    np.testing.assert_array_equal(buffer.finish()['state__native_success'][1:], [True])
    with pytest.raises(CandidateStop, match='episode_already_completed'):
        recorder.step(command)
    assert len(env.received) == 1
    recorded = buffer.finish()
    np.testing.assert_array_equal(recorded['command__environment_action'], command[None, :])
    np.testing.assert_array_equal(recorded['obs__qpos'], np.array([[0], [1]], dtype=np.float32))
    np.testing.assert_array_equal(recorded['sim_time_ns'], [0, 50_000_000])
    command[:] = 0
    np.testing.assert_array_equal(recorded['command__environment_action'][0], env.received[0])


@pytest.mark.parametrize('field,value', [
    ('control_mode', 'pd_joint_delta_pos'),
    ('provider', 'maniskill_official_ppo'),
    ('backend_id', 'mujoco'),
])
def test_unregistered_ee_binding_fails_before_native_import(field, value, monkeypatch):
    mode = 'pd_ee_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='PickCube-v1',
                  provider=native_ppo_ee.PROVIDER, robot_id='panda', method='POLICY_ROLLOUT',
                  control_mode=mode, backend_id='sapien')
    recipe[field] = value
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('An invalid binding attempted a native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    with pytest.raises(ValueError):
        native_ppo_ee.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


def test_two_ee_recipes_are_closed_without_evidence_and_count_one_policy_task(tmp_path, monkeypatch):
    identities = {mode: {'fixture_identity': 'reviewed-model-source-assets', 'mode': mode}
                  for mode in ('pd_ee_delta_pos', 'pd_ee_delta_pose')}
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime_root, package_asset_root, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    recipe_ids = ['maniskill.PickCube-v1.panda.ppo.' + mode + '.v1' for mode in identities]
    result = catalog.get_catalog(recipe_ids=recipe_ids)
    items = result['items']
    coverage = next(row for row in result['coverage'] if row['benchmark_id'] == 'maniskill')
    assert coverage['implemented_policy_tasks'] == 1 and coverage['validated_policy_tasks'] == 0
    assert len(items) == 2 and {item['id'] for item in items} == set(recipe_ids)
    for item in items:
        mode = item['control_mode']
        assert item['id'] == assets.MODES[mode]['recipe_id']
        assert item['provider'] == native_ppo_ee.PROVIDER == 'maniskill_official_ppo_ee'
        assert (item['task_id'], item['robot_id'], item['method'], item['backend_id']) == (
            'PickCube-v1', 'panda', 'POLICY_ROLLOUT', 'sapien')
        assert item['execution']['ppo_ee_native_assets'] == identities[mode]
        assert not item['available'] and item['validation_evidence'] is None
    assert provider_registry.load_provider(native_ppo_ee.PROVIDER) is native_ppo_ee


def test_existing_joint_delta_ppo_provider_identity_is_retired_after_layout_migration():
    assert retired_provider_identity('maniskill_official_ppo') == (
        '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad')


@pytest.mark.parametrize('mode', list(assets.MODES))
def test_checkpoint_from_another_binding_is_rejected_before_load(tmp_path, monkeypatch, mode):
    from local_platform.generation.native_ppo_ee import policy
    path = tmp_path / 'model.pt'
    path.write_bytes(b'wrong model')
    fixed = dict(assets.MODES[mode], checkpoint_bytes=path.stat().st_size)
    monkeypatch.setitem(assets.MODES, mode, fixed)
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy({'control_mode': mode, 'checkpoint': {'path': str(path)}}, object())


@pytest.mark.parametrize('mode', list(assets.MODES))
def test_selected_metadata_digest_is_bound_before_native_assets(tmp_path, monkeypatch, mode):
    import hashlib
    fixed = dict(assets.MODES[mode])
    source = tmp_path / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / ppo_assets.SOURCE_RELATIVE
    source.parent.mkdir(parents=True)
    source.write_bytes(b'# fixed source fixture')
    model_root = tmp_path / '.models/maniskill-ppo' / assets.REVISION / 'PickCube-v1'
    model_root.mkdir(parents=True)
    model = model_root / fixed['checkpoint_name']; model.write_bytes(b'fixed model')
    original = b'{"mode":1}'
    metadata = model_root / fixed['metadata_name']; metadata.write_bytes(b'{"mode":2}')
    monkeypatch.setattr(assets, 'SOURCE_SHA256', hashlib.sha256(source.read_bytes()).hexdigest())
    fixed.update(checkpoint_sha256=hashlib.sha256(model.read_bytes()).hexdigest(), checkpoint_bytes=model.stat().st_size,
                 metadata_sha256=hashlib.sha256(original).hexdigest(), metadata_bytes=len(original))
    monkeypatch.setitem(assets.MODES, mode, fixed)
    with pytest.raises(ValueError, match='official metadata'):
        assets.asset_identity(tmp_path, tmp_path / 'mani_skill/assets', mode, fresh=True)


def test_changed_installed_ik_code_invalidates_frozen_execution(tmp_path, monkeypatch):
    site = tmp_path / 'site'; module = site / 'pytorch_kinematics'; module.mkdir(parents=True)
    source = module / 'chain.py'; source.write_bytes(b'# original Jacobian code')
    dist = site / 'pytorch_kinematics-0.7.6.dist-info'; dist.mkdir()
    (dist / 'METADATA').write_text('Metadata-Version: 2.1\nName: pytorch-kinematics\nVersion: 0.7.6\n')
    (dist / 'RECORD').write_text('pytorch_kinematics-0.7.6.dist-info/METADATA,,\npytorch_kinematics/chain.py,,\n')
    monkeypatch.setattr(ppo_assets, 'DEPENDENCIES', {'pytorch-kinematics': 'pytorch_kinematics'})
    monkeypatch.setattr(ppo_assets, 'DEPENDENCY_METADATA', ())
    mode = 'pd_ee_delta_pos'
    def identity(runtime, package, control, fresh=False):
        return {'runtime_root': str(tmp_path), 'package_root': str(site / 'mani_skill'), 'control_mode': control,
                'ik_dependencies': assets.dependency_identity(site, fresh=fresh)}
    expected = identity(tmp_path, site / 'mani_skill/assets', mode)
    monkeypatch.setattr(assets, 'asset_identity', identity)
    assert assets.verify_assets(expected, mode) == expected
    source.write_bytes(b'# mutated Jacobian code')
    with pytest.raises(ValueError, match='IK dependency'):
        assets.verify_assets(expected, mode)
