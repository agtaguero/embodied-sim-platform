"""Shared assertions parametrized over every original task binding."""


import importlib


import pytest
from types import SimpleNamespace


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos', 'generation_source_replay_liftpeg_joint'])
def test_loader_preserves_raw_values_and_native_singleton_state_batch_family_1(tmp_path, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    assert actions.dtype == np.float32 and actions.tobytes() == expected.tobytes()
    assert np.any(np.abs(actions) > 1)
    assert {category + '/' + key: value.shape for (category, values) in initial.items() for (key, value) in values.items()} == {key: (1, width) for (key, width) in fixed['source']['state_layout'].items()}
    with h5py.File(tmp_path / 'trajectory.h5', 'r') as data:
        for (category, values) in initial.items():
            for (key, value) in values.items():
                assert value.tobytes() == data['traj_42/env_states/' + category + '/' + key][0:1].tobytes()


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_joint'])
@pytest.mark.parametrize('mutation', ['action_width', 'action_dtype', 'nonfinite_action', 'missing_state', 'state_width', 'state_length', 'nonfinite_late_state', 'linked_episode'])
def test_loader_rejects_incomplete_or_nonfinite_source_before_native_family_2(tmp_path, mutation, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        group = data['traj_42']
        if mutation in {'action_width', 'action_dtype'}:
            del group['actions']
            group.create_dataset('actions', data=np.zeros((3, 3 if mutation == 'action_width' else 8), np.float64 if mutation == 'action_dtype' else np.float32))
        elif mutation == 'nonfinite_action':
            group['actions'][1, 0] = np.nan
        elif mutation == 'nonfinite_late_state':
            group['env_states/actors/goal_region'][-1, 2] = np.inf
        elif mutation == 'linked_episode':
            data.move('traj_42', 'original')
            data['traj_42'] = h5py.SoftLink('/original')
        else:
            del group['env_states/articulations/panda']
            if mutation != 'missing_state':
                shape = (3, 31) if mutation == 'state_length' else (4, 30)
                group.create_dataset('env_states/articulations/panda', data=np.zeros(shape, np.float32))
    with pytest.raises(ValueError):
        source.load_episode(fixed, episode)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos'])
def test_replay_restores_once_submits_all_source_actions_and_retains_terminal_observation_family_3(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions))
    (arrays, result) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert env.resets == [episode['seed']] and len(env.restores) == 1
    assert np.asarray(env.commands).tobytes() == expected.tobytes()
    assert arrays['command__environment_action'].tobytes() == expected.tobytes()
    assert actions.tobytes() == expected.tobytes()
    assert arrays['obs__qpos'].shape == (4, 9)
    assert arrays['state__articulations_panda'].shape == (4, 31)
    assert arrays['obs__rgb_base_camera'][:, 0, 0, 0].tolist() == [0, 1, 2, 3]
    assert arrays['state__native_success'][1:].tolist() == [False, False, True]
    assert not arrays['state__native_terminated'].any()
    assert not arrays['truncated'].any()
    assert arrays['sim_time_ns'].tolist() == [0, 50000000, 100000000, 150000000]
    assert result['initial_state_max_abs_error'] == 0
    assert {key: value.shape for (key, value) in arrays.items() if key.startswith('state__') and not key.startswith('state__native_')} == {'state__actors_cube': (4, 13), 'state__actors_goal_region': (4, 13), 'state__actors_table-workspace': (4, 13), 'state__articulations_panda': (4, 31)}
    for (category, values) in initial.items():
        for (key, value) in values.items():
            assert env.restores[0][category][key].tobytes() == value.tobytes()
            assert arrays['state__' + category + '_' + key][0].tobytes() == value[0].tobytes()
    assert arrays['state__articulations_panda'][0, :7].tobytes() == initial['articulations']['panda'][0, :7].tobytes()


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pokecube_joint', 'tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos', 'tests.generation.test_generation_source_replay_pusht_pos', 'tests.generation.test_generation_source_replay_liftpeg_joint', 'tests.generation.test_generation_source_replay_rollball_pose'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pokecube_pose', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos', 'generation_source_replay_pokecube_joint', 'generation_source_replay_pusht_pose', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos', 'generation_source_replay_pusht_pos', 'generation_source_replay_liftpeg_joint', 'generation_source_replay_rollball_pose'])
@pytest.mark.parametrize('kind, reason', [('initial', 'initial_state_success'), ('terminated', 'source_actions_exhausted_without_native_success'), ('truncated', 'source_actions_exhausted_without_native_success'), ('exhausted', 'source_actions_exhausted_without_native_success')])
def test_historical_source_success_cannot_override_current_native_failure_family_4(tmp_path, kind, reason, family_module):
    family = importlib.import_module(family_module)
    CandidateStop = family.CandidateStop
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=0 if kind == 'initial' else None, end=kind)
    with pytest.raises(CandidateStop, match=reason):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1
    assert len(env.commands) == (0 if kind == 'initial' else len(actions))


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pokecube_joint', 'tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos', 'tests.generation.test_generation_source_replay_pusht_pos', 'tests.generation.test_generation_source_replay_liftpeg_joint', 'tests.generation.test_generation_source_replay_rollball_pose'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pokecube_pose', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos', 'generation_source_replay_pokecube_joint', 'generation_source_replay_pusht_pose', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos', 'generation_source_replay_pusht_pos', 'generation_source_replay_liftpeg_joint', 'generation_source_replay_rollball_pose'])
def test_incompatible_restore_is_execution_error_without_a_recovery_attempt_family_5(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, changed_restore=True)
    with pytest.raises(ValueError, match='initial state differs'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and (not env.commands)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pokecube_joint', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pokecube_joint', 'generation_source_replay_pushcube_joint', 'generation_source_replay_liftpeg_joint'])
def test_request_cannot_extend_native_horizon_family_6(tmp_path, family_module):
    family = importlib.import_module(family_module)
    CandidateStop = family.CandidateStop
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((60, 8), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 50 and len(env.restores) == 1


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos'])
def test_provider_stops_after_first_execution_error_and_emits_actual_rejection_family_7(tmp_path, family_module):
    family = importlib.import_module(family_module)
    runtime = family.runtime
    (attempted, events) = ([], [])
    spec = {'recipe': {'task_id': 'PullCube-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10, 'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024 ** 3}}

    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for (kind, fields) in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos'])
def test_metadata_binds_historical_collection_and_preserves_finite_index_family_8(family_module):
    family = importlib.import_module(family_module)
    copy = family.copy
    source = family.source
    source_replay = family.source_replay
    fixed = source.definition()
    metadata = copy.deepcopy(fixed['source_metadata_binding'])
    metadata['episodes'] = [{'episode_id': index, 'episode_seed': 100 + index, 'elapsed_steps': 50, 'control_mode': source.MODE, 'reset_kwargs': {}, 'success': True} for index in range(1024)]
    episodes = source.metadata_index(metadata, fixed)
    spec = {'execution': {'official_source': {'source': fixed, 'episodes': episodes}}, 'request': {'seed': 42}}
    assert source_replay.selected_episode(spec, 0)['key'] == 'traj_42'
    assert len({source_replay.selected_episode(spec, index)['key'] for index in range(1024)}) == 1024
    with pytest.raises(ValueError, match='cannot repeat'):
        source_replay.selected_episode(spec, 1024)
    metadata['commit_info']['commit_id'] = 'different'
    with pytest.raises(ValueError, match='collection metadata'):
        source.metadata_index(metadata, fixed)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_joint', 'generation_source_replay_liftpeg_joint'])
@pytest.mark.parametrize('raw', [[0.8] * 7 + [0.5], [2.5, -3, 1.25, -1.75, 0.2, -0.3, 2, -0.5], [0.2] * 7 + [2.25]])
def test_joint_delta_and_absolute_gripper_commands_are_never_clipped_or_projected_family_9(tmp_path, raw, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    raw = np.asarray([raw], np.float32)
    env = ReplayEnv(initial, success_at=1)
    (arrays, result) = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    assert env.commands[0].tobytes() == arrays['command__environment_action'][0].tobytes() == raw[0].tobytes()
    assert result['out_of_range_transitions'] == int(np.any(np.abs(raw) > 1))
    assert not any(('rotation' in key for key in result))


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_joint', 'generation_source_replay_liftpeg_joint'])
@pytest.mark.parametrize('width', [3, 4, 6, 7])
def test_loader_rejects_stick_position_and_pose_widths_family_10(tmp_path, width, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        del data['traj_42/actions']
        data['traj_42/actions'] = np.zeros((episode['steps'], width), np.float32)
    with pytest.raises(ValueError, match='float32 T x 8'):
        source.load_episode(fixed, episode)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos'])
@pytest.mark.parametrize('leaf', ['actors/goal_region', 'actors/table-workspace', 'articulations/panda'])
def test_initial_restore_must_preserve_goal_table_and_robot_without_repair_family_11(tmp_path, leaf, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    (category, name) = leaf.split('/')

    class CorruptRestoreEnv(ReplayEnv):

        def set_state_dict(self, value):
            super().set_state_dict(value)
            self.state[category][name][0, 0] += 0.01
    env = CorruptRestoreEnv(initial)
    with pytest.raises(ValueError, match='initial state differs'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and (not env.commands)
    assert env.state[category][name][0, 0] != initial[category][name][0, 0]


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pushcube_joint', 'generation_source_replay_liftpeg_joint'])
def test_native_success_on_horizon_retains_complete_terminal_observation_family_12(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=50)
    original_step = env.step

    def step(command):
        (obs, reward, terminated, _, info) = original_step(command)
        return (obs, reward, terminated, env.steps == 50, info)
    env.step = step
    (arrays, _) = runtime.run_episode(env, np.zeros((50, 8), np.float32), initial, episode, buffer(), capture=capture)
    assert arrays['obs__qpos'].shape[0] == 51
    assert arrays['state__native_success'][1:][-1] and arrays['state__native_truncated'][-1] and not arrays['state__native_terminated'][-1]


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_joint', 'tests.generation.test_generation_source_replay_pullcube_pos'], ids=['generation_source_replay_pullcube_joint', 'generation_source_replay_pullcube_pos'])
def test_source_binding_is_checked_fresh_and_cannot_change_after_freeze_family_13(monkeypatch, family_module):
    family = importlib.import_module(family_module)
    copy = family.copy
    source = family.source
    current = {'source': source.definition(), 'episodes': [{}] * 1024}
    recipe = {'id': source.RECIPE_ID, 'provider': source.PROVIDER, 'method': 'SOURCE_REPLAY', 'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'task_id': 'PullCube-v1', 'robot_id': 'panda', 'control_mode': source.MODE, 'official_source_id': source.SOURCE_ID}
    spec = {'recipe': recipe, 'request': {'max_candidates': 20}, 'execution': {'runtime_root': '/fixed', 'official_source': copy.deepcopy(current)}}
    calls = []

    def identity(source_id, root, *, fresh=False):
        calls.append((source_id, root, fresh))
        return current
    monkeypatch.setattr(source, 'source_identity', identity)
    assert source.verify_source(spec) == current
    assert calls == [(source.SOURCE_ID, '/fixed', True)]
    spec['execution']['official_source']['source']['files']['trajectory.h5']['sha256'] = 'changed'
    with pytest.raises(ValueError, match='changed after plan freeze'):
        source.verify_source(spec)
    spec['execution']['official_source'] = copy.deepcopy(current)
    spec['recipe']['control_mode'] = 'pd_ee_delta_pose'
    with pytest.raises(ValueError, match='Unregistered'):
        source.verify_source(spec)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pokecube_joint'], ids=['generation_source_replay_pokecube_pose', 'generation_source_replay_pokecube_joint'])
def test_replay_restores_once_submits_all_source_actions_and_retains_terminal_observation_family_14(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions))
    (arrays, result) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert env.resets == [episode['seed']] and len(env.restores) == 1
    assert np.asarray(env.commands).tobytes() == expected.tobytes()
    assert arrays['command__environment_action'].tobytes() == expected.tobytes()
    assert actions.tobytes() == expected.tobytes()
    assert arrays['obs__qpos'].shape == (4, 9)
    assert arrays['state__articulations_panda'].shape == (4, 31)
    assert arrays['obs__rgb_base_camera'][:, 0, 0, 0].tolist() == [0, 1, 2, 3]
    assert arrays['state__native_success'][1:].tolist() == [False, False, True]
    assert not arrays['state__native_terminated'].any()
    assert not arrays['truncated'].any()
    assert arrays['sim_time_ns'].tolist() == [0, 50000000, 100000000, 150000000]
    assert result['initial_state_max_abs_error'] == 0


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose'], ids=['generation_source_replay_pokecube_pose', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose'])
def test_request_cannot_extend_native_horizon_family_15(tmp_path, family_module):
    family = importlib.import_module(family_module)
    CandidateStop = family.CandidateStop
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((60, 7), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 50 and len(env.restores) == 1


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pokecube_joint'], ids=['generation_source_replay_pokecube_pose', 'generation_source_replay_pokecube_joint'])
def test_provider_stops_after_first_execution_error_and_emits_actual_rejection_family_16(tmp_path, family_module):
    family = importlib.import_module(family_module)
    runtime = family.runtime
    (attempted, events) = ([], [])
    spec = {'recipe': {'task_id': 'PokeCube-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10, 'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024 ** 3}}

    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for (kind, fields) in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pokecube_pose', 'tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose', 'tests.generation.test_generation_source_replay_rollball_pose'], ids=['generation_source_replay_pokecube_pose', 'generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose', 'generation_source_replay_rollball_pose'])
def test_rotation_inside_component_box_is_not_preprojected_by_adapter_family_17(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    raw = np.array([[0.2, -0.3, 0.4, 0.8, 0.8, 0.2, 0.5]], np.float32)
    assert np.max(np.abs(raw[0])) < 1 and np.linalg.norm(raw[0, 3:6]) > 1
    env = ReplayEnv(initial, success_at=len(raw))
    (arrays, result) = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    assert env.commands[0].tobytes() == arrays['command__environment_action'][0].tobytes() == raw[0].tobytes()
    assert result['rotation_radial_projection_transitions'] == result['out_of_range_transitions'] == 1


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pushcube_pose', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos'])
def test_provider_stops_after_first_execution_error_and_emits_actual_rejection_family_18(tmp_path, family_module):
    family = importlib.import_module(family_module)
    runtime = family.runtime
    (attempted, events) = ([], [])
    spec = {'recipe': {'task_id': 'PushCube-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10, 'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024 ** 3}}

    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for (kind, fields) in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pullcube_pose'], ids=['generation_source_replay_pushcube_pose', 'generation_source_replay_pullcube_pose'])
def test_native_success_on_horizon_retains_complete_terminal_observation_family_19(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=50)
    original_step = env.step

    def step(command):
        (obs, reward, terminated, _, info) = original_step(command)
        return (obs, reward, terminated, env.steps == 50, info)
    env.step = step
    (arrays, _) = runtime.run_episode(env, np.zeros((50, 7), np.float32), initial, episode, buffer(), capture=capture)
    assert arrays['obs__qpos'].shape[0] == 51
    assert arrays['state__native_success'][1:][-1] and arrays['state__native_truncated'][-1] and not arrays['state__native_terminated'][-1]


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pushcube_pose', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos'])
def test_xy_alignment_does_not_override_native_cube_height_failure_family_20(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)

    class HeightEnv(ReplayEnv):

        def step(self, command):
            (obs, reward, terminated, truncated, _) = super().step(command)
            cube = self.state['actors']['cube'][0]
            cube[:2] = self.state['actors']['goal_region'][0, :2]
            cube[2] = 0.03 if self.steps == 1 else 0.02
            return (obs, reward, terminated, truncated, {'success': bool(cube[2] < 0.025)})
    env = HeightEnv(initial)
    (arrays, _) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.commands) == len(actions)
    assert arrays['command__environment_action'].tobytes() == expected.tobytes()
    assert arrays['state__native_success'][1:].tolist() == [False, True, True]
    assert arrays['state__actors_cube'][1, 2] > 0.025
    assert arrays['state__actors_cube'][2, 2] < 0.025


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pushcube_pose', 'tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pushcube_pose', 'generation_source_replay_pushcube_joint', 'generation_source_replay_pushcube_pos'])
@pytest.mark.parametrize('leaf', ['actors/cube', 'actors/goal_region', 'actors/table-workspace', 'articulations/panda'])
def test_nonfinite_restored_state_stops_without_a_second_restore_or_step_family_21(tmp_path, leaf, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    (category, key) = leaf.split('/')

    class NonfiniteEnv(ReplayEnv):

        def set_state_dict(self, value):
            super().set_state_dict(value)
            self.state[category][key][0, 0] = np.nan
    env = NonfiniteEnv(initial)
    with pytest.raises(ValueError, match='nonfinite'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.restores) == 1 and (not env.commands)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_pos'])
@pytest.mark.parametrize('mutation', ['action_width', 'action_dtype', 'nonfinite_action', 'missing_state', 'state_width', 'state_length', 'nonfinite_late_state', 'linked_episode'])
def test_loader_rejects_incomplete_or_nonfinite_source_before_native_family_22(tmp_path, mutation, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        group = data['traj_42']
        if mutation in {'action_width', 'action_dtype'}:
            del group['actions']
            group.create_dataset('actions', data=np.zeros((3, 3 if mutation == 'action_width' else 4), np.float64 if mutation == 'action_dtype' else np.float32))
        elif mutation == 'nonfinite_action':
            group['actions'][1, 0] = np.nan
        elif mutation == 'nonfinite_late_state':
            group['env_states/actors/goal_region'][-1, 2] = np.inf
        elif mutation == 'linked_episode':
            data.move('traj_42', 'original')
            data['traj_42'] = h5py.SoftLink('/original')
        else:
            del group['env_states/articulations/panda']
            if mutation != 'missing_state':
                shape = (3, 31) if mutation == 'state_length' else (4, 30)
                group.create_dataset('env_states/articulations/panda', data=np.zeros(shape, np.float32))
    with pytest.raises(ValueError):
        source.load_episode(fixed, episode)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_pos'])
def test_request_cannot_extend_native_horizon_family_23(tmp_path, family_module):
    family = importlib.import_module(family_module)
    CandidateStop = family.CandidateStop
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=None)
    with pytest.raises(CandidateStop, match='native_horizon'):
        runtime.run_episode(env, np.zeros((60, 4), np.float32), initial, episode, buffer(1000), capture=capture)
    assert len(env.commands) == 50 and len(env.restores) == 1


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_pos'])
@pytest.mark.parametrize('raw', [[0.8, 0.8, 0.8, 0.5], [2.5, -3, 1.25, -1.75], [0.2, -0.3, 0.4, 2.25]])
def test_position_and_absolute_gripper_commands_are_never_clipped_or_projected_family_24(tmp_path, raw, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    raw = np.asarray([raw], np.float32)
    env = ReplayEnv(initial, success_at=1)
    (arrays, result) = runtime.run_episode(env, raw, initial, episode, buffer(), capture=capture)
    assert env.commands[0].tobytes() == arrays['command__environment_action'][0].tobytes() == raw[0].tobytes()
    assert result['out_of_range_transitions'] == int(np.any(np.abs(raw) > 1))
    assert not any(('rotation' in key for key in result))


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_pos'])
@pytest.mark.parametrize('width', [3, 6, 7, 8])
def test_loader_rejects_stick_pose_and_joint_widths_family_25(tmp_path, width, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    with h5py.File(tmp_path / 'trajectory.h5', 'a') as data:
        del data['traj_42/actions']
        data['traj_42/actions'] = np.zeros((episode['steps'], width), np.float32)
    with pytest.raises(ValueError, match='float32 T x 4'):
        source.load_episode(fixed, episode)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pullcube_pos', 'tests.generation.test_generation_source_replay_pushcube_pos'], ids=['generation_source_replay_pullcube_pos', 'generation_source_replay_pushcube_pos'])
def test_native_success_on_horizon_retains_complete_terminal_observation_family_26(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (_, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=50)
    original_step = env.step

    def step(command):
        (obs, reward, terminated, _, info) = original_step(command)
        return (obs, reward, terminated, env.steps == 50, info)
    env.step = step
    (arrays, _) = runtime.run_episode(env, np.zeros((50, 4), np.float32), initial, episode, buffer(), capture=capture)
    assert arrays['obs__qpos'].shape[0] == 51
    assert arrays['state__native_success'][1:][-1] and arrays['state__native_truncated'][-1] and not arrays['state__native_terminated'][-1]


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos', 'tests.generation.test_generation_source_replay_rollball_pose'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos', 'generation_source_replay_rollball_pose'])
def test_loader_preserves_raw_values_and_native_singleton_state_batch_family_27(tmp_path, family_module):
    family = importlib.import_module(family_module)
    episode_fixture = family.episode_fixture
    h5py = family.h5py
    np = family.np
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    assert actions.dtype == np.float32 and actions.tobytes() == expected.tobytes()
    assert np.any(np.abs(actions) > 1)
    assert {category + '/' + key: value.shape for (category, values) in initial.items() for (key, value) in values.items()} == {key: (1, width) for (key, width) in fixed['source']['state_layout'].items()}
    with h5py.File(tmp_path / 'trajectory.h5', 'r') as data:
        for (category, values) in initial.items():
            for (key, value) in values.items():
                assert value.tobytes() == data['traj_50/env_states/' + category + '/' + key][0:1].tobytes()


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos'])
def test_replay_restores_once_submits_all_source_actions_and_retains_terminal_observation_family_28(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    np = family.np
    runtime = family.runtime
    source = family.source
    (fixed, episode, expected) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions))
    (arrays, result) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert env.resets == [episode['seed']] and len(env.restores) == 1
    assert np.asarray(env.commands).tobytes() == expected.tobytes()
    assert arrays['command__environment_action'].tobytes() == expected.tobytes()
    assert actions.tobytes() == expected.tobytes()
    assert arrays['obs__qpos'].shape == (4, 7)
    assert arrays['state__articulations_panda_stick'].shape == (4, 27)
    assert arrays['obs__rgb_base_camera'][:, 0, 0, 0].tolist() == [0, 1, 2, 3]
    assert arrays['state__native_success'][1:].tolist() == [False, False, True]
    assert not arrays['state__native_terminated'].any()
    assert not arrays['truncated'].any()
    assert arrays['sim_time_ns'].tolist() == [0, 50000000, 100000000, 150000000]
    assert result['initial_state_max_abs_error'] == 0
    assert result['unsaved_task_attributes_unchanged']
    assert result['fixed_goal_reset_max_abs_error'] == {'goal_Tee': 0.0, 'goal_ee': 0.0}
    assert {key: value.shape for (key, value) in arrays.items() if key.startswith('state__') and not key.startswith('state__native_')} == {'state__actors_Tee': (4, 13), 'state__actors_goal_Tee': (4, 13), 'state__actors_goal_ee': (4, 13), 'state__actors_table-workspace': (4, 13), 'state__articulations_panda_stick': (4, 27)}
    assert arrays['state__articulations_panda_stick'][0, :7].tobytes() == initial['articulations']['panda_stick'][0, :7].tobytes()
    assert env.state['articulations']['panda_stick'][0, :7].tobytes() == initial['articulations']['panda_stick'][0, :7].tobytes()


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos'])
@pytest.mark.parametrize('attribute', ['world_to_goal_trans', 'tee_render', 'homo_uv', 'uv_grid'])
def test_unsaved_native_task_attributes_cannot_change_during_restore_family_29(tmp_path, attribute, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)

    class ChangedTaskEnv(ReplayEnv):

        def set_state_dict(self, value):
            super().set_state_dict(value)
            getattr(self, attribute).flat[0] += 0.1
    env = ChangedTaskEnv(initial)
    with pytest.raises(ValueError, match='unsaved task attributes changed'):
        runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert getattr(env, attribute).flat[0] == pytest.approx(0.1)
    assert len(env.restores) == 1 and (not env.commands)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos'])
@pytest.mark.parametrize('delta, accepted', [(3.5e-06, True), (2e-05, False)])
def test_source_goal_rounding_is_preserved_but_incompatible_goals_fail_before_restore_family_30(tmp_path, delta, accepted, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions))
    env.state['actors']['goal_Tee'][0, 0] += delta
    if accepted:
        (arrays, result) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
        assert result['fixed_goal_reset_max_abs_error']['goal_Tee'] == pytest.approx(delta, abs=1e-08)
        assert arrays['state__actors_goal_Tee'][0].tobytes() == initial['actors']['goal_Tee'][0].tobytes()
        assert len(env.restores) == 1
    else:
        with pytest.raises(ValueError, match='source fixed goal disagrees'):
            runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
        assert not env.restores and (not env.commands)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos'])
def test_only_native_success_applies_without_end_zone_or_robot_static_requirements_family_31(tmp_path, family_module):
    family = importlib.import_module(family_module)
    ReplayEnv = family.ReplayEnv
    SimpleNamespace = family.SimpleNamespace
    buffer = family.buffer
    capture = family.capture
    episode_fixture = family.episode_fixture
    runtime = family.runtime
    source = family.source
    (fixed, episode, _) = episode_fixture(tmp_path)
    (actions, initial) = source.load_episode(fixed, episode)
    env = ReplayEnv(initial, success_at=len(actions))
    env.ee_end_zone = False
    env.agent = SimpleNamespace(is_static=lambda *args: False)
    (arrays, _) = runtime.run_episode(env, actions, initial, episode, buffer(), capture=capture)
    assert len(env.commands) == len(actions) and arrays['state__native_success'][-1]
    assert arrays['obs__qvel'][-1].any()


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pusht_pose', 'tests.generation.test_generation_source_replay_pusht_pos'], ids=['generation_source_replay_pusht_pose', 'generation_source_replay_pusht_pos'])
def test_provider_stops_after_first_execution_error_and_emits_actual_rejection_family_32(tmp_path, family_module):
    family = importlib.import_module(family_module)
    runtime = family.runtime
    (attempted, events) = ([], [])
    spec = {'recipe': {'task_id': 'PushT-v1'}, 'request': {'max_candidates': 20, 'target_episodes': 10, 'seed': 42, 'max_wall_seconds': 300, 'max_bytes': 1024 ** 3}}

    def broken(index, seed, deadline, remaining_bytes):
        attempted.append(index)
        raise ValueError('native singleton state mismatch')
    with pytest.raises(runtime.StructuralReplayError, match='singleton state mismatch'):
        runtime.fail_fast_loop(spec, tmp_path, lambda kind, **fields: events.append((kind, fields)), broken)
    assert attempted == [0]
    rejected = [fields for (kind, fields) in events if kind == 'candidate']
    assert len(rejected) == 1 and rejected[0]['status'] == 'rejected'
    assert rejected[0]['reason'] == 'native_execution_error' and rejected[0]['error_type'] == 'ValueError'


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_source_replay_pushcube_joint', 'tests.generation.test_generation_source_replay_liftpeg_joint'], ids=['generation_source_replay_pushcube_joint', 'generation_source_replay_liftpeg_joint'])
@pytest.mark.parametrize('mutation', ['joint_scale', 'arm_absolute', 'use_target', 'interpolation', 'normalization', 'controller_class', 'config_class', 'same_name_controller', 'same_name_config', 'same_name_gripper', 'same_name_gripper_config', 'action_order', 'gripper_delta', 'gripper_class', 'gripper_config_class', 'damping', 'tcp', 'robot', 'finger_order', 'action_width', 'action_dtype', 'gripper_range', 'arm_only', 'joint_order', 'mimic'])
def test_native_guard_rejects_different_joint_or_gripper_control_semantics_family_33(monkeypatch, mutation, family_module):
    family = importlib.import_module(family_module)
    SimpleNamespace = family.SimpleNamespace
    native_controller_fixture = family.native_controller_fixture
    np = family.np
    runtime = family.runtime
    (native, assets) = native_controller_fixture(monkeypatch)
    runtime.validate_native(native, assets)
    arm = native.agent.controller.controllers['arm']
    gripper = native.agent.controller.controllers['gripper']
    if mutation == 'joint_scale':
        arm.config.lower = -0.05
    elif mutation == 'arm_absolute':
        arm.config.use_delta = False
    elif mutation == 'use_target':
        arm.config.use_target = True
    elif mutation == 'interpolation':
        arm.config.interpolate = True
    elif mutation == 'normalization':
        arm.config.normalize_action = False
    elif mutation in {'controller_class', 'same_name_controller'}:
        arm.__class__ = type('PDJointPosController' if mutation == 'same_name_controller' else 'PDEEPosController', (SimpleNamespace,), {})
    elif mutation in {'config_class', 'same_name_config'}:
        arm.config.__class__ = type('PDJointPosControllerConfig' if mutation == 'same_name_config' else 'PDEEPosControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'action_order':
        native.agent.controller.action_mapping = {'gripper': (0, 1), 'arm': (1, 8)}
    elif mutation == 'same_name_gripper':
        gripper.__class__ = type('PDJointPosMimicController', (SimpleNamespace,), {})
    elif mutation == 'same_name_gripper_config':
        gripper.config.__class__ = type('PDJointPosMimicControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'gripper_delta':
        gripper.config.use_delta = True
    elif mutation == 'gripper_class':
        gripper.__class__ = type('PDJointPosController', (SimpleNamespace,), {})
    elif mutation == 'gripper_config_class':
        gripper.config.__class__ = type('PDJointPosControllerConfig', (SimpleNamespace,), {})
    elif mutation == 'action_width':
        native.single_action_space.shape = (7,)
    elif mutation == 'action_dtype':
        native.single_action_space.dtype = np.float64
    elif mutation == 'gripper_range':
        gripper.config.lower = 0
    elif mutation == 'arm_only':
        native.agent.controller.controllers.pop('gripper')
    elif mutation == 'damping':
        arm.config.damping = 10
    elif mutation == 'tcp':
        native.agent.ee_link_name = 'panda_hand'
    elif mutation == 'robot':
        native.agent.uid = 'panda_stick'
    elif mutation == 'finger_order':
        native.agent.robot.get_active_joints = lambda : [SimpleNamespace(name=key) for key in runtime.ARM + list(reversed(runtime.FINGERS))]
    elif mutation == 'joint_order':
        arm.config.joint_names = list(reversed(runtime.ARM))
    else:
        gripper.config.mimic = {}
    with pytest.raises(ValueError):
        runtime.validate_native(native, assets)


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_ppo_two_robot_stack', 'tests.generation.test_generation_ppo_two_robot_pick'], ids=['generation_ppo_two_robot_stack', 'generation_ppo_two_robot_pick'])
def test_catalog_real_robot_list_and_identity_gate_family_34(tmp_path, monkeypatch, family_module):
    family = importlib.import_module(family_module)
    MODE = family.MODE
    admission_evidence_fields = family.admission_evidence_fields
    assets = family.assets
    catalog = family.catalog
    provider = family.provider
    provider_registry = family.provider_registry
    from local_platform.runners import maniskill
    (evidence, calls, identity) = ({}, [], {'fixed': 'publication'})
    monkeypatch.setattr(catalog, 'runtime_root', lambda : tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python', source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda : evidence)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: identity)

    def missing(task, root, robot):
        assert isinstance(robot, str)
        calls.append(robot)
        return []
    monkeypatch.setattr(maniskill, 'missing_assets', missing)
    assert list(assets.MODES) == [MODE]
    recipe_id = assets.MODES[MODE]['recipe_id']
    get_item = lambda : catalog.get_catalog(recipe_ids=[recipe_id])['items'][0]
    first = get_item()
    assert not first['available'] and first['robot_id'] == ['panda_wristcam', 'panda_wristcam']
    assert calls == ['panda_wristcam', 'panda_wristcam']
    evidence[recipe_id] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1, **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    assert get_item()['available']
    identity['fixed'] = 'changed'
    assert not get_item()['available']
    assert provider_registry.load_provider(provider.PROVIDER) is provider


@pytest.mark.parametrize('family_module', ['tests.generation.test_generation_ppo_two_robot_pick', 'tests.generation.test_generation_ppo_pusht', 'tests.generation.test_generation_ppo_lift'], ids=['generation_ppo_two_robot_pick', 'generation_ppo_pusht', 'generation_ppo_lift'])
def test_transforms3d_initialization_binding_detects_code_changes_and_missing_files_family_35(tmp_path, monkeypatch, family_module):
    family = importlib.import_module(family_module)
    NS = family.NS
    assets = family.assets
    module = tmp_path / 'transforms3d'
    module.mkdir()
    for filename in ('__init__.py', 'euler.py', 'quaternions.py', '_version.py'):
        (module / filename).write_text('# fixed initialization dependency\n')
    metadata = tmp_path / 'transforms3d-0.4.2.dist-info/METADATA'
    metadata.parent.mkdir()
    metadata.write_text('Name: transforms3d\nVersion: 0.4.2\n')
    dist = NS(metadata={'Name': 'transforms3d'}, version='0.4.2', files=[metadata.relative_to(tmp_path)], locate_file=lambda path: tmp_path / path)
    from local_platform.generation.maniskill_shared import ppo_assets
    monkeypatch.setattr(ppo_assets.importlib.metadata, 'distributions', lambda **kwargs: [dist])
    bound = assets.initialization_dependency_identity(tmp_path, fresh=True)
    assert bound['transforms3d']['version'] == '0.4.2'
    assert set(bound['transforms3d']['files']) == {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'}
    (module / 'euler.py').write_text('# changed initialization implementation\n')
    changed = assets.initialization_dependency_identity(tmp_path, fresh=True)
    assert changed != bound
    frozen = dict(control_mode='pd_joint_delta_pos', runtime_root=str(tmp_path), package_root=str(tmp_path), initialization_dependencies=bound)
    monkeypatch.setattr(assets, 'asset_identity', lambda *args, **kwargs: dict(frozen, initialization_dependencies=changed))
    with pytest.raises(ValueError, match='initialization dependency'):
        assets.verify_assets(frozen, 'pd_joint_delta_pos')
    (module / 'euler.py').unlink()
    with pytest.raises(ValueError, match='source is incomplete'):
        assets.initialization_dependency_identity(tmp_path, fresh=True)


@pytest.mark.parametrize('family_module,sink_task', [
    ('tests.generation.test_robocasa_mimicgen_sink_spout_source', None),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOnSinkFaucet'),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOffSinkFaucet'),
], ids=['sink_spout', 'sink_on', 'sink_off'])
@pytest.mark.parametrize('bad', [{'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]}, {'fixture_refs': {}}, {'fixture_refs': {}, 'object_cfgs': None}, {'fixture_refs': {}, 'object_cfgs': []}, {'fixture_refs': {}, 'object_cfgs': [{'name': 'missing-info'}]}, {'fixture_refs': {}, 'object_cfgs': [{'info': None}]}, {'fixture_refs': {}, 'object_cfgs': [{'info': {'mjcf_path': ''}}]}, {'fixture_refs': {}, 'object_cfgs': [{'info': {'mjcf_path': 123}}]}, {'fixture_refs': None, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]}, {'fixture_refs': [], 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]}, {'fixture_refs': {'sink': 'invented'}, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]}])
def test_missing_invalid_or_fabricated_metadata_is_rejected_family_36(sink_source, bad, family_module):
    family = importlib.import_module(family_module)
    atomic_json = family.atomic_json
    file_hash = family.file_hash
    source = family.source
    f = sink_source
    episode = f['episodes'][0]
    path = f['data'] / 'extras' / episode['key'] / 'ep_meta.json'
    atomic_json(path, bad)
    episode.update(fixture_refs=bad.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs with MJCF paths'):
        source.build_index(f['data'], f['root'], f['binding'])
    destination = f['root'] / 'invalid-input'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


@pytest.mark.parametrize('family_module,sink_task', [
    ('tests.generation.test_robocasa_mimicgen_sink_spout_source', None),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOnSinkFaucet'),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOffSinkFaucet'),
], ids=['sink_spout', 'sink_on', 'sink_off'])
@pytest.mark.parametrize('reference', ['xml', 'first-object', 'last-object'])
def test_every_xml_and_object_resource_requires_the_frozen_subset_family_37(sink_source, reference, family_module):
    family = importlib.import_module(family_module)
    atomic_json = family.atomic_json
    file_hash = family.file_hash
    gzip = family.gzip
    read_json = family.read_json
    source = family.source
    f = sink_source
    episode = f['episodes'][-1]
    directory = f['data'] / 'extras' / episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory / 'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory / 'ep_meta.json')
        metadata['object_cfgs'][0 if reference == 'first-object' else -1]['info']['mjcf_path'] = missing
        atomic_json(directory / 'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory / 'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('family_module,sink_task', [
    ('tests.generation.test_robocasa_mimicgen_sink_spout_source', None),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOnSinkFaucet'),
    ('tests.generation.test_robocasa_mimicgen_sink_source', 'TurnOffSinkFaucet'),
], ids=['sink_spout', 'sink_on', 'sink_off'])
def test_original_converter_still_rejects_empty_refs_family_38(sink_source, family_module):
    family = importlib.import_module(family_module)
    MODALITY = family.MODALITY
    base = family.base
    f = sink_source
    (mapping, forward, _) = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='fixture references'):
        base.build_index(f['data'], f['root'], f['binding'])


@pytest.fixture
def sink_source(tmp_path, monkeypatch, family_module, sink_task):
    factory = importlib.import_module(family_module).sink_source.__wrapped__
    if sink_task is None:
        return factory(tmp_path, monkeypatch)
    return factory(tmp_path, monkeypatch, SimpleNamespace(param=sink_task))
