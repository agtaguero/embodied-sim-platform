"""LiftPegUpright keeps the official state/action contract and its fixed 50-step horizon."""
import builtins
from contextlib import nullcontext
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog, native_ppo_lift, provider_registry
from local_platform.generation.native_ppo_lift import assets, policy
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.acceptance import admission_evidence_fields

MODES = ('pd_ee_delta_pose', 'pd_joint_delta_pos')


def test_capture_preserves_native_state32_and_rgb_without_reordering(monkeypatch):
    state = np.arange(32, dtype=np.float32)[None, :]
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))

    def frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}

    monkeypatch.setattr(native_ppo_lift, 'observation_frame', frame)
    recorded = native_ppo_lift.capture(env, state)
    np.testing.assert_array_equal(recorded['obs__policy_state'], state[0])
    assert not np.shares_memory(recorded['obs__policy_state'], state)
    assert recorded['obs__rgb_base_camera'].shape == (2, 2, 3)
    state[:] = -1
    assert recorded['obs__policy_state'][31] == 31
    for invalid in (np.zeros((1, 54), dtype=np.float32), np.zeros((1, 35), dtype=np.float32),
                    np.zeros(32, dtype=np.float32), np.zeros((2, 32), dtype=np.float32),
                    np.zeros((1, 32), dtype=np.float64), np.full((1, 32), np.nan, dtype=np.float32)):
        with pytest.raises(ValueError):
            native_ppo_lift.policy_state(invalid)


def test_all_modes_record_and_submit_exact_actor_values_with_native_success():
    for mode, dimension in zip(MODES, (7, 8)):
        raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]

        class Env:
            single_action_space = NS(shape=(dimension,))
            control_timestep = .05
            received = []

            @property
            def unwrapped(self):
                return self

            def reset(self, *, seed):
                return np.zeros((1, 32), dtype=np.float32), {'success': False}

            def step(self, command):
                self.received.append(command.copy())
                # Native success needs neither a static robot nor a grasp.
                return np.ones((1, 32), dtype=np.float32), 1., False, True, {
                    'success': True, 'is_robot_static': False, 'is_grasped': False}

        env = Env()
        buffer = EpisodeBuffer(max_steps=50, max_bytes=4096, deadline=float('inf'))
        recorder = native_ppo_lift.RawPolicyRecordingEnv(env, buffer, seed=42,
            capture=lambda env, obs: {'obs__policy_state': native_ppo_lift.policy_state(obs)})
        recorder.reset(seed=42)
        with pytest.raises(CandidateStop) as stopped:
            recorder.step(native_ppo_lift.raw_command(raw, mode))
        assert stopped.value.success and stopped.value.reason == 'native_success'
        np.testing.assert_array_equal(env.received[0], raw[0])
        result = buffer.finish()
        np.testing.assert_array_equal(result['command__environment_action'], raw)
        assert result['obs__policy_state'].shape == (2, 32)
        assert buffer.terminated == [True] and buffer.truncated == [False]
        with pytest.raises(CandidateStop, match='episode_already_completed'):
            recorder.step(native_ppo_lift.raw_command(raw, mode))
        assert len(env.received) == 1
        for invalid in (raw.astype(np.float64), raw[0], np.full_like(raw, np.inf)):
            with pytest.raises(ValueError):
                native_ppo_lift.raw_command(invalid, mode)
        description = native_ppo_lift.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
        fields = description['observation_fields']['policy_state']
        assert [(x['field'], x['offset_start'], x['offset_stop_exclusive']) for x in fields['fields_in_order']] == [
            ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
            ('extra.obj_pose', 25, 32)]
        assert fields['dimension'] == 32
        assert '50' in description['end_condition'] and '80' not in description['end_condition']
        assert '50' in description['official_evaluation_difference']
        assert 'quaternion_to_matrix(peg.q), "XYZ")[:, 2]' in description['native_success_definition']
        assert 'abs(peg.z - 0.12) < 0.005' in description['native_success_definition']
        assert 'y-axis' in description['official_success_docstring_note']
        assert 'no static or grasp' in description['native_success_definition']
        assert 'normalized by 3' in description['native_reward']
        assert 'transforms3d.euler.euler2quat(pi/2, 0, 0)' in description['native_initialization']
        assert not description['command_fields']['environment_action']['recording_clipping']


@pytest.mark.parametrize('foreign_initialization', [False, True])
def test_generate_can_reach_native_success_at_step50_without_task_mutation(monkeypatch, tmp_path, foreign_initialization):
    """Exercise the generation loop with an inert fake native module, without simulation."""
    from local_platform.runners import maniskill
    runtime = tmp_path / 'runtime'
    package = tmp_path / 'mani_skill'
    asset_root = runtime / '.runtimes/assets/maniskill'
    monkeypatch.setenv('MS_ASSET_DIR', str(asset_root))
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path / 'matplotlib'))
    binding = dict(package_root=str(package), runtime_root=str(runtime), source={'sha256': 'source-fixture'},
                   checkpoint={'sha256': 'checkpoint-fixture'}, metadata={'sha256': 'metadata-fixture'},
                   initialization_dependencies={'transforms3d': {'module_root': str(tmp_path / 'transforms3d')}})
    raw = np.linspace(-3, 4, 8, dtype=np.float32)[None, :]
    observed = {}

    class Env:
        single_action_space = NS(shape=(8,))
        control_timestep = .05
        control_freq = 20
        sim_freq = 100
        device = 'fixture-device'
        steps = 0
        closed = False

        @property
        def unwrapped(self):
            return self

        def reset(self, *, seed):
            assert seed == 42
            return np.zeros((1, 32), dtype=np.float32), {'success': False}

        def step(self, command):
            np.testing.assert_array_equal(command, raw[0])
            self.steps += 1
            return np.full((1, 32), self.steps, dtype=np.float32), .25, False, self.steps == 50, {
                'success': self.steps == 50, 'is_robot_static': False, 'is_grasped': False}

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
               'mani_skill.utils': NS(download_asset=download),
               'mani_skill.utils.registration': NS(REGISTERED_ENVS={'LiftPegUpright-v1': object()})}
    original_import = builtins.__import__

    def fake_native(name, *args, **kwargs):
        return modules[name] if name in modules else original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fake_native)
    monkeypatch.setattr(native_ppo_lift.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(native_ppo_lift.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(native_ppo_lift, '_runtime_paths', lambda _: (asset_root, tmp_path))
    monkeypatch.setattr(native_ppo_lift, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(native_ppo_lift, 'validate_joint', lambda *args: None)
    monkeypatch.setattr(native_ppo_lift, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(native_ppo_lift, 'capture', lambda env, obs: {'obs__policy_state': native_ppo_lift.policy_state(obs)})
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(native_ppo_lift, 'generation_loop',
                        lambda spec, output, emit, candidate, **kwargs: candidate(0, 42, float('inf'), 1000000))
    mode = 'pd_joint_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='LiftPegUpright-v1', robot_id='panda',
                  method='POLICY_ROLLOUT', backend_id='sapien', provider=native_ppo_lift.PROVIDER, control_mode=mode)
    spec = dict(recipe=recipe, request={'max_steps': 100}, execution={'ppo_lift_native_assets': binding})
    if foreign_initialization:
        with pytest.raises(ValueError, match='initialization dependency from a different source'):
            native_ppo_lift.generate(spec, tmp_path, None)
        assert not observed and env.steps == 0
        return
    data, profile, quality, provenance = native_ppo_lift.generate(spec, tmp_path, None)
    assert env.steps == 50 and env.closed
    assert observed['task'] == 'LiftPegUpright-v1' and observed['max_episode_steps'] == 50
    assert observed['reward_mode'] == 'normalized_dense' and observed['num_envs'] == 1
    assert observed['sim_backend'] == 'physx_cuda' and observed['robot_uids'] == 'panda'
    assert data['obs__policy_state'].shape == (51, 32)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 50, axis=0))
    assert quality['native_success'] and provenance['horizon'] == 50 and provenance['policy_state_dimension'] == 32
    assert download.prompt_yes_no is original_prompt


def test_wrong_task_robot_recipe_rejected_before_native_import(monkeypatch):
    mode = MODES[0]
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='LiftPegUpright-v1', robot_id='panda',
                  provider=native_ppo_lift.PROVIDER, method='POLICY_ROLLOUT', backend_id='sapien', control_mode=mode)
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding attempted native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    for key, value in [('task_id', 'PokeCube-v1'), ('robot_id', 'fetch'), ('control_mode', 'pd_ee_delta_pos'),
                       ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1')]:
        with pytest.raises(ValueError, match='binding'):
            native_ppo_lift.generate(dict(recipe=dict(recipe, **{key: value}), request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation42', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent32(tmp_path, monkeypatch, damage):
    mode = 'pd_ee_delta_pose'
    body = b'LiftPegUpright synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((7, 32), dtype=np.float32))}
    if damage == 'observation42':
        weights['actor.weight'] = Tensor(np.zeros((7, 42), dtype=np.float32))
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
    assert calls == [(32, 7, 'cpu')]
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
            if path.name == 'lift_peg_upright.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match={'source': 'source/checkpoint', 'checkpoint': 'source/checkpoint',
                                          'metadata': 'official metadata', 'native_source': 'native source'}[damage]):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


def test_only_two_published_recipes_require_matching_current_identity_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    identities = {mode: {'model_metadata_native': 'lift32', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    assert set(assets.MODES) == set(MODES)
    ids = [assets.MODES[mode]['recipe_id'] for mode in MODES]
    get_items = lambda: catalog.get_catalog(recipe_ids=ids)['items']
    items = get_items()
    assert len(items) == 2 and all(not item['available'] for item in items)
    assert all(item['task_id'] == 'LiftPegUpright-v1' and item['provider'] == native_ppo_lift.PROVIDER for item in items)
    first = items[0]
    evidence[first['id']] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    admitted = get_items()
    assert [item['id'] for item in admitted if item['available']] == [first['id']]
    assert next(item for item in admitted if item['id'] == first['id'])['validation_status'] == 'validated_partial'
    identities[first['control_mode']]['model_metadata_native'] = 'changed'
    assert all(not item['available'] for item in get_items())
    assert provider_registry.load_provider(native_ppo_lift.PROVIDER) is native_ppo_lift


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
