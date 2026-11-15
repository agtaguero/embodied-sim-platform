"""Official PPO command semantics, source isolation and independent admission."""
import builtins
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from tests.generation.ppo_native_types import CONTROLLERS, native_controller_types as native_controller_types

from local_platform.generation.maniskill_shared import ppo_assets, ppo_policy
from local_platform.generation import catalog, native_ppo, provider_registry
from local_platform.generation.native_ppo import assets, official
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


def test_normalized_commands_preserve_order_and_clip_without_changing_policy_output():
    raw = np.array([[-3, -.7, .25, 0, .9, 1.2, -1, 4]], dtype=np.float64)
    original = raw.copy()
    command = native_ppo.normalized_command(raw)
    assert command.shape == (8,) and command.dtype == np.float32
    np.testing.assert_array_equal(command, np.array([-1, -.7, .25, 0, .9, 1, -1, 1], dtype=np.float32))
    np.testing.assert_array_equal(raw, original)
    assert not np.shares_memory(command, raw)


@pytest.mark.parametrize('action', [
    np.zeros(8, dtype=np.float32),
    np.full((1, 8), np.inf, dtype=np.float32),
    np.full((1, 8), '0.25'),
], ids=['unbatched', 'nonfinite', 'nonnumeric'])
def test_invalid_policy_commands_are_rejected(action):
    with pytest.raises(ValueError):
        native_ppo.normalized_command(action)


def test_state_snapshot_keeps_official_flatten_order_and_copies_values():
    observation = np.arange(42, dtype=np.float32)[None, :]
    state = native_ppo.policy_state(observation)
    assert state.shape == (42,) and state.dtype == np.float32
    np.testing.assert_array_equal(state, np.arange(42, dtype=np.float32))
    assert not np.shares_memory(state, observation)
    observation[:] = -1
    assert state[18] == 18 and state[41] == 41


@pytest.mark.parametrize('observation', [
    np.zeros(42, dtype=np.float32),
    np.zeros((1, 42), dtype=np.float64),
    np.full((1, 42), np.nan, dtype=np.float32),
], ids=['unbatched', 'wrong_dtype', 'nonfinite'])
def test_invalid_policy_state_is_rejected(observation):
    with pytest.raises(ValueError):
        native_ppo.policy_state(observation)


@pytest.mark.parametrize('field,value', [
    ('task_id', 'PushCube-v1'),
    ('method', 'SCRIPT_PLANNER'),
    ('backend_id', 'mujoco'),
])
def test_unregistered_rollout_binding_fails_before_native_import(field, value, monkeypatch):
    recipe = dict(id=native_ppo.RECIPE_ID, task_id='PickCube-v1', provider=native_ppo.PROVIDER,
                  robot_id='panda', method='POLICY_ROLLOUT', control_mode='pd_joint_delta_pos', backend_id='sapien')
    recipe[field] = value
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('An invalid binding attempted a native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    with pytest.raises(ValueError):
        native_ppo.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


@pytest.fixture
def reviewed_definitions(tmp_path, monkeypatch):
    source = tmp_path / 'ppo_fast.py'
    source.write_text('''import unavailable_training_dependency
raise AssertionError("The training module top level must not execute")

def layer_init(layer, std=np.sqrt(2), bias_const=0.0):
    return layer * std + bias_const

class Agent(nn.Module):
    def __init__(self, n_obs, n_act, device=None):
        super().__init__()
        self.n_act = n_act

    def get_action_and_value(self, obs, action=None):
        return layer_init(obs, std=self.n_act, bias_const=torch.marker), Normal
''')
    monkeypatch.setattr(ppo_policy, 'SOURCE_SHA256', hashlib.sha256(source.read_bytes()).hexdigest())

    class Module:
        def __init__(self):
            self.module_initialized = True

    normal = object()
    torch_module = NS(nn=NS(Module=Module), marker=3,
                      distributions=NS(Normal=normal, normal=NS(Normal=normal)))
    return source, torch_module, normal


def test_official_definitions_execute_unchanged_without_training_top_level(reviewed_definitions):
    source, torch_module, normal = reviewed_definitions
    agent_class = ppo_policy.load_agent_class(source, torch_module)
    agent = agent_class(42, 8, device='cpu')
    value, distribution = agent.get_action_and_value(2)
    assert agent_class.__name__ == 'Agent' and agent.module_initialized
    assert value == 19 and distribution is normal


def test_modified_official_source_is_rejected_before_definition_execution(reviewed_definitions):
    source, _, _ = reviewed_definitions
    source.write_bytes(source.read_bytes() + b'\n# unreviewed mutation\n')
    # No usable torch object: verification must reject before consulting it.
    with pytest.raises(ValueError):
        ppo_policy.load_agent_class(source, object())


def test_single_ppo_recipe_is_closed_without_matching_trajectory_evidence(tmp_path, monkeypatch):
    identity = {'fixture_identity': 'reviewed-model-source-assets'}
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    def fresh_identity(*args, fresh):
        assert fresh is True
        return identity
    monkeypatch.setattr(assets, 'asset_identity', fresh_identity)
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    result = catalog.get_catalog(recipe_ids=[native_ppo.RECIPE_ID])
    items = result['items']
    coverage = next(row for row in result['coverage'] if row['benchmark_id'] == 'maniskill')
    assert coverage['implemented_policy_tasks'] == 1 and coverage['validated_policy_tasks'] == 0
    assert len(items) == 1
    item = items[0]
    assert item['id'] == native_ppo.RECIPE_ID and item['provider'] == native_ppo.PROVIDER
    assert (item['task_id'], item['robot_id'], item['method'], item['control_mode'], item['backend_id']) == (
        'PickCube-v1', 'panda', 'POLICY_ROLLOUT', 'pd_joint_delta_pos', 'sapien')
    assert item['execution']['ppo_native_assets'] == identity
    assert not item['available'] and item['validation_evidence'] is None
    assert provider_registry.load_provider(native_ppo.PROVIDER) is native_ppo


def test_existing_motionplanning_provider_identities_are_retired_after_layout_migration():
    identities = {
        'maniskill_motionplanning': '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0',
        'maniskill_so100_motionplanning': 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24',
        'maniskill_xarm6_motionplanning': 'f40d4caf30cd5264f6364bb18395c2480d1de7158c257cd05fff92d386140097',
    }
    assert {name: retired_provider_identity(name) for name in identities} == identities


def test_checkpoint_digest_is_verified_before_deserialization(tmp_path, monkeypatch):
    checkpoint = tmp_path / 'checkpoint.pt'
    checkpoint.write_bytes(b'changed checkpoint')
    monkeypatch.setitem(assets.MODE, 'checkpoint_bytes', checkpoint.stat().st_size)
    # Deliberately omit source and torch: changed model bytes must fail first.
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        official.load_policy({'checkpoint': {'path': str(checkpoint)}}, object())


def controller_fixture(tmp_path):
    arm = CONTROLLERS['PDJointPosController'](config=NS(joint_names=native_ppo.ARM_JOINTS, normalize_action=True, use_delta=True,
        use_target=False, interpolate=False, drive_mode='force', lower=-.1, upper=.1))
    gripper = CONTROLLERS['PDJointPosMimicController'](config=NS(joint_names=native_ppo.FINGER_JOINTS, normalize_action=True, use_delta=False,
        use_target=False, interpolate=False, drive_mode='force', lower=-.01, upper=.04,
        mimic={'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}), control_joint_indices=np.array([0]))
    urdf = tmp_path / 'panda_v2.urdf'
    native = NS(control_mode='pd_joint_delta_pos', obs_mode='state', gpu_sim_enabled=True, num_envs=1,
        agent=NS(uid='panda', arm_joint_names=native_ppo.ARM_JOINTS, urdf_path=str(urdf),
            robot=NS(get_active_joints=lambda: [NS(name=n) for n in native_ppo.ARM_JOINTS + native_ppo.FINGER_JOINTS]),
            controller=NS(controllers={'arm': arm, 'gripper': gripper}, action_mapping={'arm': (0, 7), 'gripper': (7, 8)})),
        single_action_space=NS(shape=(8,), low=np.full(8, -1), high=np.ones(8)))
    return native, {'urdf_path': str(urdf)}


@pytest.mark.parametrize('change', ['delta_gripper', 'target_relative_arm'])
def test_panda_delta_arm_and_absolute_gripper_semantics_are_bound(tmp_path, change):
    native, identity = controller_fixture(tmp_path)
    native_ppo.validate_native(native, identity)
    controllers = native.agent.controller.controllers
    if change == 'delta_gripper':
        controllers['gripper'].config.use_delta = True
    else:
        controllers['arm'].config.use_target = True
    with pytest.raises(ValueError, match='mapping differs'):
        native_ppo.validate_native(native, identity)


@pytest.mark.parametrize('changed', [b'{"state":2}', b'{"state":1}\n'], ids=['digest', 'size'])
def test_official_metadata_mutation_is_rejected(tmp_path, monkeypatch, changed):
    source = tmp_path / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / ppo_assets.SOURCE_RELATIVE
    source.parent.mkdir(parents=True)
    source.write_bytes(b'# fixed official source fixture')
    model = tmp_path / '.models/maniskill-ppo' / assets.REVISION / 'PickCube-v1/ppo_pd_joint_delta_pos_ckpt.pt'
    model.parent.mkdir(parents=True)
    model.write_bytes(b'fixed checkpoint fixture')
    original = b'{"state":1}'
    metadata = model.with_name(assets.MODE['metadata_name'])
    metadata.write_bytes(changed)
    monkeypatch.setattr(assets, 'SOURCE_SHA256', hashlib.sha256(source.read_bytes()).hexdigest())
    monkeypatch.setitem(assets.MODE, 'checkpoint_sha256', hashlib.sha256(model.read_bytes()).hexdigest())
    monkeypatch.setitem(assets.MODE, 'checkpoint_bytes', model.stat().st_size)
    monkeypatch.setitem(assets.MODE, 'metadata_sha256', hashlib.sha256(original).hexdigest())
    monkeypatch.setitem(assets.MODE, 'metadata_bytes', len(original))
    # No native assets are supplied: metadata must reject before native setup.
    with pytest.raises(ValueError, match='official metadata'):
        assets.asset_identity(tmp_path, tmp_path / 'mani_skill/assets', fresh=True)
