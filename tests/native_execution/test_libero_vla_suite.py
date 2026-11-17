"""Exercise temporal boundaries and continuous random streams without a simulator."""
from types import SimpleNamespace
import sys

import numpy as np
import pytest

from local_platform.libero_execution.suite import evaluate_suite, WARMUP_ACTION
from local_platform.vla.libero_suite import SuitePolicy, observation_input


def observation(step):
    return {'agentview_image': np.full((256, 256, 3), step % 256, np.uint8),
            'robot0_eye_in_hand_image': np.full((256, 256, 3), (step+1) % 256, np.uint8),
            'robot0_eef_pos': np.array([step, 0, 0], np.float64),
            'robot0_eef_quat': np.array([0, 0, 0, 1.]), 'robot0_gripper_qpos': np.zeros(2)}


class Model:
    execution_horizon = 5
    def __init__(self): self.seeds, self.observed, self.history = [], [], 0
    def reset(self, seed): self.seeds.append(seed); self.rng = np.random.RandomState(seed)
    def reset_episode(self): self.history += 1
    def predict_chunk(self, obs, language):
        self.observed.append((obs, language))
        return self.rng.uniform(-1, 1, (8, 7)).astype(np.float32)


def run(tmp_path, monkeypatch, *, success_at=None, episodes=2, fail=False):
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(manual_seed=lambda seed: None))
    instances, samples, actions = [], [], []
    class Environment:
        def __init__(self, **kwargs):
            assert kwargs['camera_heights'] == kwargs['camera_widths'] == 256
            assert kwargs['control_freq'] == 20 and kwargs['controller'] == 'OSC_POSE'
            self.seeds, self.states, self.queries, self.closed = [], [], [], False
            instances.append(self)
        def seed(self, seed): self.seeds.append(seed); np.random.seed(seed)
        def reset(self): samples.append(np.random.random()); self.steps = 0
        def set_init_state(self, state): self.states.append(state.copy()); return observation(0)
        def step(self, action):
            self.steps += 1; actions.append(np.array(action))
            if fail and self.steps == 12: raise RuntimeError('injected simulator fault')
            # done during warmup must never produce a scored success.
            return observation(self.steps), 0, True, {}
        def check_success(self): self.queries.append(self.steps); return self.steps == success_at
        def close(self): self.closed = True
    model = Model()
    policy = SuitePolicy(model, {'a': 'first', 'b': 'second'}, 7)
    tasks = [{'entry': {'id': key, 'suite': 'libero_spatial', 'native_index': i}, 'bddl': 'fixture',
              'states': [np.array([n, 1.]) for n in range(episodes)]} for i, key in enumerate(('a', 'b'))]
    config = {'seed': 7, 'environment_seed': 0, 'episodes_per_task': episodes, 'max_steps': 3,
              'episodes': 2*episodes, 'capture_video': False, 'run_id': 'fixture'}
    try:
        result = evaluate_suite(config, tasks, policy, tmp_path, environment_factory=Environment)
    finally:
        assert all(env.closed for env in instances)
    return result, model, policy, instances, samples, actions


@pytest.mark.parametrize('success_at,steps,success', [(11, 1, True), (13, 3, True), (10, 3, False), (None, 3, False)])
def test_first_last_and_warmup_success_boundaries(tmp_path, monkeypatch, success_at, steps, success):
    result, model, policy, envs, samples, actions = run(tmp_path, monkeypatch, success_at=success_at)
    cases = [row for task in result['tasks'] for row in task['cases']]
    assert len(cases) == 4
    assert all(row['steps'] == steps and row['success'] is success and row['warmup_steps'] == 10 for row in cases)
    assert [env.seeds for env in envs] == [[0], []]
    np.testing.assert_array_equal(samples, np.random.RandomState(0).random_sample(4))
    assert np.random.random() == np.random.RandomState(7).random_sample()
    assert model.seeds == [7] and model.history == 4 and policy.forwards == 4
    assert [text for _, text in model.observed] == ['first', 'first', 'second', 'second']
    assert all(obs['agentview_image'][0, 0, 0] == 10 for obs, _ in model.observed)
    assert all(obs['robot0_eye_in_hand_image'][0, 0, 0] == 11 for obs, _ in model.observed)
    for offset in range(0, len(actions), 10+steps):
        np.testing.assert_array_equal(actions[offset:offset+10], [WARMUP_ACTION]*10)
    assert all(env.queries == list(range(11, 11+steps))*2 for env in envs)
    assert all([state[0] for state in env.states] == [0, 1] for env in envs)


def test_new_suite_restarts_rng_and_chunk_tail_does_not_cross_episodes(tmp_path, monkeypatch):
    first = run(tmp_path, monkeypatch)
    second = run(tmp_path, monkeypatch)
    np.testing.assert_array_equal(first[-1], second[-1])
    # Four episodes: inference happens once per episode; no leftover 5-step chunk leaks.
    model = np.random.RandomState(7)
    expected = [model.uniform(-1, 1, (8, 7)).astype(np.float32)[:3] for _ in range(4)]
    actual = np.array(first[-1]).reshape(4, 13, 7)[:, 10:]
    np.testing.assert_array_equal(actual, expected)


def test_simulator_exception_closes_environment_without_completed_result(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match='injected simulator'):
        run(tmp_path, monkeypatch, fail=True)


def test_raw_camera_is_not_resized_or_flipped_and_invalid_image_never_infers():
    obs = observation(10)
    obs['agentview_image'][0, 0] = [1, 2, 3]
    prepared = observation_input(obs)
    np.testing.assert_array_equal(prepared['agentview_image'], obs['agentview_image'])
    assert prepared['robot0_eef_pos'].dtype == np.float32
    model = Model(); policy = SuitePolicy(model, {'a': 'native'}, 7)
    policy.select_task('a'); policy.reset()
    obs['agentview_image'] = np.zeros((128,128,3), np.uint8)
    with pytest.raises(ValueError, match='raw 256'): policy.get_action(obs)
    assert not model.observed
