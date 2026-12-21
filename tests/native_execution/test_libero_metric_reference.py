"""Complete upstream metric with synthetic vector environments and checkpoint.

Run in the independent LIBERO interpreter. This proves callback/control-flow
wiring, not native physics, model accuracy or official score equivalence.
"""
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.libero_execution.reference import load_metric, MetricAlgorithm
from local_platform.libero_execution import metric_evidence
from local_platform.runners.libero import _configure_source
from local_platform.vla.libero_metric import MetricPolicy


@pytest.mark.native
@pytest.mark.parametrize('sequence', [False, True])
def test_original_parallel_batches_keep_extra_lanes_and_native_done_rules(tmp_path, monkeypatch, sequence):
    torch = pytest.importorskip('torch', reason='Complete LIBERO metric test needs the dedicated native environment')
    monkeypatch.setattr(metric_evidence.multiprocessing, 'get_start_method', lambda **_: 'spawn')
    source = Path(__file__).resolve().parents[2] / '.runtimes/sources/libero-source'
    if not source.is_dir(): pytest.skip('Locked LIBERO source is not installed')
    monkeypatch.setattr(__import__('sys'), 'path', list(__import__('sys').path))
    monkeypatch.setenv('LIBERO_CONFIG_PATH', str(tmp_path / 'libero-config'))
    _configure_source(tmp_path, str(source))
    metric = load_metric(source)
    native = {'resets': 0, 'steps': [], 'states': [], 'closed': False, 'parallel': False, 'state_reads': 0}

    def obs(lane, step):
        return {'agentview_image': np.full((128, 128, 3), step, np.uint8),
                'robot0_eye_in_hand_image': np.full((128, 128, 3), lane, np.uint8),
                'robot0_eef_pos': np.array([lane, step, 0.], np.float64),
                'robot0_eef_quat': np.array([0., 0., 0., 1.]),
                'robot0_gripper_qpos': np.zeros(2), 'robot0_joint_pos': np.zeros(7)}

    class Vector:
        def __init__(self, factories):
            assert len(factories) == 2
            native['parallel'] = True
        def reset(self):
            self.steps = 0; native['resets'] += 1; native['steps'].append(0)
        def set_init_state(self, values):
            native['states'].append(values.tolist())
            return [obs(i, 0) for i in range(2)]
        def step(self, actions):
            self.steps += 1; native['steps'][-1] += 1
            if self.steps <= 5:
                np.testing.assert_array_equal(actions, np.zeros((2, 7)))
                done = [True, True]  # Native warmup ignores this success signal.
            else:
                assert actions.shape == (2, 7)
                done = [self.steps == 6, self.steps == 8]
            return [obs(i, self.steps) for i in range(2)], [0., 0.], done, [{}, {}]
        def close(self): native['closed'] = True
        def get_sim_state(self):
            native['state_reads'] += 1
            return [np.zeros(4), np.zeros(4)]

    class Checkpoint:
        execution_horizon = 2
        def __init__(self): self.seeds, self.resets, self.inputs = [], 0, []
        def reset(self, seed): self.seeds.append(seed)
        def reset_episode(self): self.resets += 1
        def predict_chunk(self, observation, instruction):
            self.inputs.append((observation, instruction))
            return np.zeros((4, 7), np.float32)

    checkpoint = Checkpoint(); policy = MetricPolicy(checkpoint, 'fixed native language', 10000)
    class Client:
        def call(self, method, *args):
            if method == 'select_task': return policy.set_instruction('native language ' + args[0])
            return getattr(policy, method)(*args)
    algorithm = MetricAlgorithm(Client())
    monkeypatch.setattr(metric, 'SubprocVectorEnv', Vector)
    monkeypatch.setattr(metric.torch, 'load', lambda _: np.array([[10.], [20.], [30.]]))
    modalities = {'rgb': ['agentview_rgb', 'eye_in_hand_rgb'],
                  'low_dim': ['gripper_states', 'joint_states', 'eef_pos', 'eef_quat']}
    metric.ObsUtils.initialize_obs_utils_with_obs_specs({'obs': modalities})
    cfg = NS(lifelong=NS(algo='Multitask'), eval=NS(use_mp=True, num_procs=2, n_eval=3, max_steps=10),
             data=NS(img_h=128, img_w=128, obs=NS(modality=modalities), obs_key_mapping={
                 'agentview_rgb': 'agentview_image', 'eye_in_hand_rgb': 'robot0_eye_in_hand_image',
                 'gripper_states': 'robot0_gripper_qpos', 'joint_states': 'robot0_joint_pos',
                 'eef_pos': 'robot0_eef_pos', 'eef_quat': 'robot0_eef_quat'}),
             device='cpu', bddl_folder='/fixture', init_states_folder='/fixture')
    task = NS(problem_folder='fixture', bddl_file='fixture.bddl', init_states_file='fixture.init')
    monkeypatch.setattr(metric_evidence, 'load_metric', lambda _: metric)
    original_evaluate = metric.evaluate_one_task_success
    count = 2 if sequence else 1
    if sequence:
        benchmark = NS(get_task=lambda _: task, get_task_emb=lambda _: torch.zeros((1, 1)))
        selections = [{'suite': 'fixture', 'benchmark': benchmark, 'task_ids': [3, 1],
                       'task_keys': {3: 'a', 1: 'b'}}]
        result_sequence = metric_evidence.evaluate_sequence(source, cfg, algorithm, selections, tmp_path,
                                                            seed=10000, run_id='fixture', capture=False)
        assert result_sequence['suites'] == [{'suite': 'fixture', 'task_ids': ['a', 'b'], 'success_rates': [1., 1.]}]
        assert result_sequence['retry_scope'] == 'whole_task_sequence'
        assert result_sequence['completed_cases'] == 6
        assert [row['task_id'] for row in result_sequence['tasks']] == ['a', 'b']
        assert [text for _, text in checkpoint.inputs] == ['native language a'] * 8 + ['native language b'] * 8
        result = result_sequence['tasks'][0]
    else:
        result = metric_evidence.evaluate_metric(source, cfg, algorithm, task, 0, torch.zeros((1, 1)), tmp_path, run_id='fixture', capture=False)
    assert metric.SubprocVectorEnv is Vector and metric.evaluate_one_task_success is original_evaluate
    assert result['metrics']['success'] == 1. and native['parallel'] and native['closed']
    assert native['states'] == [[[10.], [20.]], [[30.], [10.]]] * count
    assert native['steps'] == [8, 8] * count and checkpoint.seeds == [10000] and checkpoint.resets == 2 * count
    assert native['state_reads'] == (16 if sequence else 0)
    assert policy.summary()['action_batches'] == 6 * count and len(checkpoint.inputs) == 8 * count
    assert [value['robot0_eef_pos'][0] for value, _ in checkpoint.inputs] == [0, 1] * (4 * count)
    # First policy input is post-warmup; next chunk sees the native step-7 image.
    assert [int(value['agentview_image'][0, 0, 0]) for value, _ in checkpoint.inputs] == [5, 5, 7, 7] * (2 * count)

    assert [row['episode_index'] for row in result['cases']] == [0, 1, 2]
    assert [row['first_success_step'] for row in result['cases']] == [1, 3, 1]
    assert [row['steps'] for row in result['cases']] == [3, 3, 3]
    assert [row['episode_index'] for row in result['excluded_lanes']] == [3]
    assert not result['official_score_comparable']
