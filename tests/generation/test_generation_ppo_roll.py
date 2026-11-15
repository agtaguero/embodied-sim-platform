"""RollBall keeps the official state/action contract and its distinct 80-step horizon."""
import builtins
from contextlib import nullcontext
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog, native_ppo_roll, provider_registry
from local_platform.generation.native_ppo_roll import assets, policy
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.acceptance import admission_evidence_fields
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

MODES = ('pd_ee_delta_pos', 'pd_ee_delta_pose', 'pd_joint_delta_pos')


def test_capture_preserves_native_state44_and_rgb_without_reordering(monkeypatch):
    state = np.arange(44, dtype=np.float32)[None, :]
    sensor = {'base_camera': {'rgb': np.zeros((1, 2, 2, 3), dtype=np.uint8)}}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))

    def frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        return {'obs__rgb_base_camera': sensor['base_camera']['rgb'][0]}

    monkeypatch.setattr(native_ppo_roll, 'observation_frame', frame)
    recorded = native_ppo_roll.capture(env, state)
    np.testing.assert_array_equal(recorded['obs__policy_state'], state[0])
    assert not np.shares_memory(recorded['obs__policy_state'], state)
    assert recorded['obs__rgb_base_camera'].shape == (2, 2, 3)
    state[:] = -1
    assert recorded['obs__policy_state'][43] == 43
    for invalid in (np.zeros((1, 54), dtype=np.float32), np.zeros((1, 35), dtype=np.float32),
                    np.zeros(44, dtype=np.float32), np.zeros((2, 44), dtype=np.float32),
                    np.zeros((1, 44), dtype=np.float64), np.full((1, 44), np.nan, dtype=np.float32)):
        with pytest.raises(ValueError):
            native_ppo_roll.policy_state(invalid)


def test_all_modes_record_and_submit_exact_actor_values_with_native_success():
    for mode, dimension in zip(MODES, (4, 7, 8)):
        raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]

        class Env:
            single_action_space = NS(shape=(dimension,))
            control_timestep = .05
            received = []

            @property
            def unwrapped(self):
                return self

            def reset(self, *, seed):
                return np.zeros((1, 44), dtype=np.float32), {'success': False}

            def step(self, command):
                self.received.append(command.copy())
                # Native success needs neither a static robot nor a grasp.
                return np.ones((1, 44), dtype=np.float32), 1., False, True, {
                    'success': True, 'is_robot_static': False, 'is_grasped': False}

        env = Env()
        buffer = EpisodeBuffer(max_steps=80, max_bytes=4096, deadline=float('inf'))
        recorder = native_ppo_roll.RawPolicyRecordingEnv(env, buffer, seed=42,
            capture=lambda env, obs: {'obs__policy_state': native_ppo_roll.policy_state(obs)})
        recorder.reset(seed=42)
        with pytest.raises(CandidateStop) as stopped:
            recorder.step(native_ppo_roll.raw_command(raw, mode))
        assert stopped.value.success and stopped.value.reason == 'native_success'
        np.testing.assert_array_equal(env.received[0], raw[0])
        result = buffer.finish()
        np.testing.assert_array_equal(result['command__environment_action'], raw)
        assert result['obs__policy_state'].shape == (2, 44)
        assert buffer.terminated == [True] and buffer.truncated == [False]
        with pytest.raises(CandidateStop, match='episode_already_completed'):
            recorder.step(native_ppo_roll.raw_command(raw, mode))
        assert len(env.received) == 1
        for invalid in (raw.astype(np.float64), raw[0], np.full_like(raw, np.inf)):
            with pytest.raises(ValueError):
                native_ppo_roll.raw_command(invalid, mode)
        description = native_ppo_roll.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
        fields = description['observation_fields']['policy_state']
        assert [(x['field'], x['offset_start'], x['offset_stop_exclusive']) for x in fields['fields_in_order']] == [
            ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
            ('extra.goal_pos', 25, 28), ('extra.ball_pose', 28, 35), ('extra.ball_vel', 35, 38),
            ('extra.tcp_to_ball_pos', 38, 41), ('extra.ball_to_goal_pos', 41, 44)]
        assert fields['dimension'] == 44
        assert '80' in description['end_condition'] and '50' not in description['end_condition']
        assert '80' in description['official_evaluation_difference']
        assert 'goal_radius=0.1' in description['native_success_definition']
        assert 'no static or grasp' in description['native_success_definition']
        assert 'reached_status' in description['native_reward']
        assert '[0.7071, 0, 0, -0.7072]' in description['native_initialization']
        assert not description['command_fields']['environment_action']['recording_clipping']


def test_generate_can_reach_native_success_at_step80_without_task_mutation(monkeypatch, tmp_path):
    """Exercise the generation loop with an inert fake native module, without simulation."""
    from local_platform.runners import maniskill
    runtime = tmp_path / 'runtime'
    package = tmp_path / 'mani_skill'
    asset_root = runtime / '.runtimes/assets/maniskill'
    monkeypatch.setenv('MS_ASSET_DIR', str(asset_root))
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path / 'matplotlib'))
    binding = dict(package_root=str(package), runtime_root=str(runtime), source={'sha256': 'source-fixture'},
                   checkpoint={'sha256': 'checkpoint-fixture'}, metadata={'sha256': 'metadata-fixture'})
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
            return np.zeros((1, 44), dtype=np.float32), {'success': False}

        def step(self, command):
            np.testing.assert_array_equal(command, raw[0])
            self.steps += 1
            return np.full((1, 44), self.steps, dtype=np.float32), .25, False, self.steps == 80, {
                'success': self.steps == 80}

        def close(self):
            self.closed = True

    env = Env()

    def make(task, **kwargs):
        observed.update(task=task, **kwargs)
        return env

    download = NS(prompt_yes_no=object())
    original_prompt = download.prompt_yes_no
    torch = NS(cuda=NS(is_available=lambda: True), set_num_threads=lambda _: None, no_grad=nullcontext)
    modules = {'gymnasium': NS(make=make), 'torch': torch, 'mani_skill.envs': NS(),
               'mani_skill.utils': NS(download_asset=download),
               'mani_skill.utils.registration': NS(REGISTERED_ENVS={'RollBall-v1': object()})}
    original_import = builtins.__import__

    def fake_native(name, *args, **kwargs):
        return modules[name] if name in modules else original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fake_native)
    monkeypatch.setattr(native_ppo_roll.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(native_ppo_roll.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(native_ppo_roll, '_runtime_paths', lambda _: (asset_root, tmp_path))
    monkeypatch.setattr(native_ppo_roll, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(native_ppo_roll, 'validate_joint', lambda *args: None)
    monkeypatch.setattr(native_ppo_roll, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(native_ppo_roll, 'capture', lambda env, obs: {'obs__policy_state': native_ppo_roll.policy_state(obs)})
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(native_ppo_roll, 'generation_loop',
                        lambda spec, output, emit, candidate, **kwargs: candidate(0, 42, float('inf'), 1000000))
    mode = 'pd_joint_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='RollBall-v1', robot_id='panda',
                  method='POLICY_ROLLOUT', backend_id='sapien', provider=native_ppo_roll.PROVIDER, control_mode=mode)
    data, profile, quality, provenance = native_ppo_roll.generate(dict(recipe=recipe,
        request={'max_steps': 100}, execution={'ppo_roll_native_assets': binding}), tmp_path, None)
    assert env.steps == 80 and env.closed
    assert observed['task'] == 'RollBall-v1' and observed['max_episode_steps'] == 80
    assert observed['reward_mode'] == 'normalized_dense' and observed['num_envs'] == 1
    assert observed['sim_backend'] == 'physx_cuda' and observed['robot_uids'] == 'panda'
    assert data['obs__policy_state'].shape == (81, 44)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 80, axis=0))
    assert quality['native_success'] and provenance['horizon'] == 80 and provenance['policy_state_dimension'] == 44
    assert download.prompt_yes_no is original_prompt


def test_wrong_task_robot_recipe_rejected_before_native_import(monkeypatch):
    mode = MODES[0]
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='RollBall-v1', robot_id='panda',
                  provider=native_ppo_roll.PROVIDER, method='POLICY_ROLLOUT', backend_id='sapien', control_mode=mode)
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding attempted native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    for key, value in [('task_id', 'PokeCube-v1'), ('robot_id', 'fetch'), ('control_mode', 'pd_joint_pos'),
                       ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1')]:
        with pytest.raises(ValueError, match='binding'):
            native_ppo_roll.generate(dict(recipe=dict(recipe, **{key: value}), request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation54', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent44(tmp_path, monkeypatch, damage):
    mode = 'pd_ee_delta_pose'
    body = b'RollBall synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((7, 44), dtype=np.float32))}
    if damage == 'observation54':
        weights['actor.weight'] = Tensor(np.zeros((7, 54), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unknown'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((7, 44), dtype=np.float64))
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
    assert calls == [(44, 7, 'cpu')]
    checkpoint.write_bytes(b'x' * len(body))
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy(binding, object())


@pytest.mark.parametrize('damage', ['metadata', 'native_source'])
def test_wrong_metadata_or_task_source_cannot_reach_scene_loading(tmp_path, monkeypatch, damage):
    mode = 'pd_joint_delta_pos'
    fixed = assets.MODES[mode]
    package = tmp_path / 'mani_skill'

    def bound_file(path, root, fresh):
        if path.name == fixed['checkpoint_name']:
            digest, size = fixed['checkpoint_sha256'], fixed['checkpoint_bytes']
        elif path.name == fixed['metadata_name']:
            digest, size = fixed['metadata_sha256'], fixed['metadata_bytes']
            if damage == 'metadata':
                digest = '0' * 64
        elif path.name == 'ppo_fast.py':
            digest, size = assets.SOURCE_SHA256, 1
        else:
            digest, size = assets.NATIVE_SHA256[path.relative_to(package).as_posix()], 1
            if path.name == 'roll_ball.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match='official metadata' if damage == 'metadata' else 'native source'):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


def test_three_recipes_require_matching_current_identity_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    identities = {mode: {'model_metadata_native': 'roll44', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    ids = [assets.MODES[mode]['recipe_id'] for mode in MODES]
    get_items = lambda: catalog.get_catalog(recipe_ids=ids)['items']
    items = get_items()
    assert len(items) == 3 and all(not item['available'] for item in items)
    assert all(item['task_id'] == 'RollBall-v1' and item['provider'] == native_ppo_roll.PROVIDER for item in items)
    first = items[0]
    evidence[first['id']] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    admitted = get_items()
    assert [item['id'] for item in admitted if item['available']] == [first['id']]
    assert next(item for item in admitted if item['id'] == first['id'])['validation_status'] == 'validated_partial'
    identities[first['control_mode']]['model_metadata_native'] = 'changed'
    assert all(not item['available'] for item in get_items())
    assert provider_registry.load_provider(native_ppo_roll.PROVIDER) is native_ppo_roll


def test_previous_official_provider_identities_are_retired_after_layout_migration():
    expected = {
        'maniskill_motionplanning': '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0',
        'maniskill_so100_motionplanning': 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24',
        'maniskill_xarm6_motionplanning': 'f40d4caf30cd5264f6364bb18395c2480d1de7158c257cd05fff92d386140097',
        'maniskill_official_ppo_pull': 'd2bba8876db53aa59cfed3a853fe0f0267baaa2252c8696767448e0119414ed7',
        'maniskill_official_ppo': '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad',
        'maniskill_official_ppo_ee': 'f8b7a0b369b8895f88d2adcbc6a9ea7477f586836fc6d299c12c41217826b5db',
        'maniskill_official_ppo_push': '3df50ac4e361e11e5f4bdecaccf91a69133a67374576d121d794f52c81c5b6ac',
        'maniskill_official_ppo_poke': '3ef683d20d17fef6a3c0d049b4b6adbcaef24484a4280dd4c5caf6e3fb085734',
    }
    assert {name: retired_provider_identity(name) for name in expected} == expected
