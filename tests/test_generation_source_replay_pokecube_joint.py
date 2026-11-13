import copy
import json
from pathlib import Path
import time
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import catalog, provider_registry, source_replay
from local_platform.generation.native import CandidateStop, EpisodeBuffer
from local_platform.generation.source_replay_pokecube_joint import runtime, source


def episode_fixture(tmp_path, steps=3):
    fixed = source.definition()
    # Values outside the nominal Box are deliberate official source commands.
    actions = (np.arange(steps * 8, dtype=np.float32).reshape(steps, 8) - 5) / np.float32(3)
    with h5py.File(tmp_path / 'trajectory.h5', 'w') as data:
        group = data.create_group('traj_44')
        group.create_dataset('actions', data=actions)
        for key, width in fixed['state_layout'].items():
            values = np.arange((steps + 1) * width, dtype=np.float32).reshape(steps + 1, width) / 100
            group.create_dataset('env_states/' + key, data=values)
    identity = {'directory': str(tmp_path), 'source': fixed}
    episode = {'key': 'traj_44', 'steps': steps, 'seed': 670758101, 'source_success': True}
    return identity, episode, actions


def test_loader_preserves_raw_values_and_native_singleton_state_batch(tmp_path):
    fixed, episode, expected = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    assert actions.dtype == np.float32 and actions.tobytes() == expected.tobytes()
    assert np.any(np.abs(actions) > 1)
    assert {category + '/' + key: value.shape for category, values in initial.items()
            for key, value in values.items()} == {key: (1, width) for key, width in fixed['source']['state_layout'].items()}
    with h5py.File(tmp_path / 'trajectory.h5', 'r') as data:
        for category, values in initial.items():
            for key, value in values.items():
                assert value.tobytes() == data['traj_44/env_states/' + category + '/' + key][0:1].tobytes()


@pytest.mark.parametrize('mutation', ['action_width', 'action_dtype', 'nonfinite_action', 'missing_state',
                                     'state_width', 'state_length', 'nonfinite_late_state', 'linked_episode'])
def test_loader_rejects_incomplete_or_nonfinite_source_before_native(tmp_path, mutation):
    fixed, episode, _ = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        group = data['traj_44']
        if mutation in {'action_width', 'action_dtype'}:
            del group['actions']
            group.create_dataset('actions', data=np.zeros((3, 7 if mutation == 'action_width' else 8),
                                                          np.float64 if mutation == 'action_dtype' else np.float32))
        elif mutation == 'nonfinite_action':
            group['actions'][1, 0] = np.nan
        elif mutation == 'nonfinite_late_state':
            group['env_states/actors/peg'][-1, 2] = np.inf
        elif mutation == 'linked_episode':
            data.move('traj_44', 'original')
            data['traj_44'] = h5py.SoftLink('/original')
        else:
            del group['env_states/articulations/panda']
            if mutation != 'missing_state':
                shape = (3, 31) if mutation == 'state_length' else (4, 30)
                group.create_dataset('env_states/articulations/panda', data=np.zeros(shape, np.float32))
    with pytest.raises(ValueError):
        source.load_episode(fixed, episode)


class ReplayEnv:
    def __init__(self, initial, success_at=2, end=None, changed_restore=False):
        self.unwrapped = self
        self.state = copy.deepcopy(initial)
        self.success_at, self.end, self.changed_restore = success_at, end, changed_restore
        self.steps, self.restores, self.resets, self.commands = 0, [], [], []
        self.control_timestep = .05

    def reset(self, *, seed):
        self.resets.append(seed)
        self.steps = 0
        return self.get_obs(), {}

    def set_state_dict(self, value):
        self.restores.append(copy.deepcopy(value))
        self.state = copy.deepcopy(value)
        if self.changed_restore:
            self.state['actors']['cube'][0, 0] += .01

    def get_state_dict(self):
        return self.state

    def get_obs(self):
        return {'step': self.steps}

    def evaluate(self):
        return {'success': self.success_at == 0}

    def step(self, command):
        self.commands.append(command.copy())
        command[:] = 99  # Recording must retain submitted values even if a backend mutates its input.
        self.steps += 1
        return self.get_obs(), .25, self.end == 'terminated', self.end == 'truncated', {'success': self.steps == self.success_at}


def capture(env, obs):
    return {'obs__rgb_base_camera': np.full((4, 4, 3), obs['step'], np.uint8),
            'obs__qpos': np.full(9, obs['step'], np.float32),
            'state__articulations_panda': np.full(31, obs['step'], np.float32)}


def buffer(max_steps=50):
    return EpisodeBuffer(max_steps, 10**7, time.monotonic() + 60)


def test_replay_restores_once_submits_exact_prefix_and_retains_terminal_observation(tmp_path):
    fixed, episode, expected = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial)
    arrays, result = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert env.resets == [episode['seed']] and len(env.restores) == 1
    assert np.asarray(env.commands).tobytes() == expected[:2].tobytes()
    assert arrays['command__environment_action'].tobytes() == expected[:2].tobytes()
    assert actions.tobytes() == expected.tobytes()
    assert arrays['obs__qpos'].shape == (3, 9)
    assert arrays['state__articulations_panda'].shape == (3, 31)
    assert arrays['obs__rgb_base_camera'][:, 0, 0, 0].tolist() == [0, 1, 2]
    assert arrays['terminated'].tolist() == [False, True]
    assert arrays['truncated'].tolist() == [False, False]
    assert arrays['sim_time_ns'].tolist() == [0, 50000000, 100000000]
    assert result['initial_state_max_abs_error'] == 0


@pytest.mark.parametrize('kind, reason', [('initial', 'initial_state_success'),
    ('terminated', 'native_terminated'), ('truncated', 'native_horizon'),
    ('exhausted', 'source_actions_exhausted_without_native_success')])
def test_historical_source_success_cannot_override_current_native_failure(tmp_path, kind, reason):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=0 if kind == 'initial' else None, end=kind)
    with pytest.raises(CandidateStop, match=reason):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1
    assert len(env.commands) == (0 if kind == 'initial' else 3 if kind == 'exhausted' else 1)


def test_incompatible_restore_is_execution_error_without_a_recovery_attempt(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    actions, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, changed_restore=True)
    with pytest.raises(ValueError, match='initial state differs'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and not env.commands


def test_request_cannot_extend_native_horizon(tmp_path):
    fixed, episode, _ = episode_fixture(tmp_path)
    _, initial = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((60, 8), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 50 and len(env.restores) == 1


def test_provider_stops_after_first_execution_error_and_emits_actual_rejection(tmp_path):
    attempted, events = [], []
    spec = {'recipe': {'task_id': 'PokeCube-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10,
            'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024**3}}
    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for kind, fields in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


def test_metadata_binds_historical_collection_and_preserves_finite_index():
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index + 2, 'episode_seed': 100 + index, 'elapsed_steps': 50,
        'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(960)]
    episodes = source.metadata_index(metadata, fixed)
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == 'traj_44'
    assert len({source_replay.selected_episode(spec, index)['key'] for index in range(960)}) == 960
    with pytest.raises(ValueError, match='cannot repeat'):
        source_replay.selected_episode(spec, 960)
    metadata['commit_info']['commit_id'] = 'different'
    with pytest.raises(ValueError, match='collection metadata'):
        source.metadata_index(metadata, fixed)


def test_joint_mode_retains_conservative_archive_family_but_pins_distinct_data():
    joint = source.definition()
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PokeCube-v1')
    episodes = [{'key': 'traj_44'}]
    def spec(value):
        return {'execution': {'official_source': {'source': value, 'episodes': episodes}}, 'request': {'seed': 0}}
    assert source.RECIPE_ID != 'maniskill.PokeCube-v1.source_replay.v1'
    assert source_replay.source_family(spec(joint), 0) == source_replay.source_family(spec(ee), 0)
    other = spec(joint)
    other['execution']['official_source']['episodes'] = [{'key': 'traj_45'}]
    assert source_replay.source_family(spec(joint), 0) != source_replay.source_family(other, 0)
    assert joint['files']['trajectory.h5']['sha256'] != ee['files']['trajectory.h5']['sha256']
    assert joint['sha256'] == joint['archive']['sha256'] == ee['sha256']


def test_catalog_routes_new_mode_without_changing_existing_replay(monkeypatch):
    from local_platform.generation.source_replay_pokecube_joint import assets
    from local_platform.generation import source_replay_maniskill_layouts
    from local_platform.runners import maniskill
    calls = []
    def joint_source(*args, **kwargs):
        calls.append(args[0])
        return {'source': source.definition(), 'episodes': [{}] * 960}
    monkeypatch.setattr(source, 'source_identity', joint_source)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, fresh: {'joint_assets': fresh})
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': '',
        'maniskill_package_asset_root': '/fixed/assets', 'python': '/fixed/python', 'versions': {}})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    new = catalog.get_catalog(recipe_ids=[source.RECIPE_ID])['items'][0]
    assert new['provider'] == source.PROVIDER and new['control_mode'] == source.MODE
    assert new['name'] == 'PokeCube-v1 · 官方示范重放 · pd_joint_delta_pos'
    assert new['method'] == 'SOURCE_REPLAY' and new['source_episode_count'] == 960
    assert not new['available'] and new['validation_status'] == 'dependencies_checked'
    assert new['execution']['pokecube_joint_replay_assets'] == {'joint_assets': True}
    assert calls == [source.SOURCE_ID]
    ee = next(item for item in source_replay.definitions() if item['task_id'] == 'PokeCube-v1')
    monkeypatch.setattr(source_replay, 'source_identity', lambda *args, **kwargs: {'source': ee, 'episodes': [{}]})
    monkeypatch.setattr(source_replay, 'physx_library_identity', lambda *args: {})
    monkeypatch.setattr(source_replay_maniskill_layouts, 'robot_asset_identity', lambda *args, **kwargs: {})
    old = catalog.get_catalog(recipe_ids=['maniskill.PokeCube-v1.source_replay.v1'])['items'][0]
    assert old['provider'] == 'maniskill_source_replay' and old['control_mode'] == 'pd_ee_delta_pos'
    assert old['name'] == 'PokeCube-v1 · 官方示范重放' and old['name'] != new['name']
    assert 'pokecube_joint_replay_assets' not in old['execution']
    assert calls == [source.SOURCE_ID]


def test_new_provider_and_registry_do_not_enter_existing_execution_identities(monkeypatch):
    before = {provider: provider_registry.code_identity(provider) for provider in
              ['maniskill_source_replay', 'maniskill_motionplanning', 'maniskill_official_ppo_poke']}
    original = Path.read_bytes
    new_paths = {'config/generation/maniskill-pokecube-joint-source.json',
                 'local_platform/generation/providers/' + source.PROVIDER + '.json',
                 'local_platform/generation/source_replay_pokecube_joint/runtime.py'}
    def changed_bytes(path):
        value = original(path)
        if path.relative_to(provider_registry.ROOT).as_posix() in new_paths:
            return value + b'isolated mutation'
        return value
    monkeypatch.setattr(Path, 'read_bytes', changed_bytes)
    assert before == {provider: provider_registry.code_identity(provider) for provider in before}
