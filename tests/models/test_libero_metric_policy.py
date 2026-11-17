"""Vector-lane chunks and the exact original ObsUtils sensor boundary."""
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.vla.libero_metric import MetricPolicy, native_observations


def observations(count=2):
    pixels = np.arange(128 * 128 * 3, dtype=np.uint8).reshape(128, 128, 3)
    rgb = np.stack([pixels.transpose(2, 0, 1)] * count).astype(np.float32) / 255
    return {'agentview_rgb': rgb, 'eye_in_hand_rgb': rgb[:, :, ::-1].copy(),
            'eef_pos': np.arange(count * 3, dtype=np.float32).reshape(count, 3),
            'eef_quat': np.tile(np.array([0, 0, 0, 1], np.float32), (count, 1)),
            'gripper_states': np.zeros((count, 2), np.float32), 'joint_states': np.zeros((count, 7), np.float32)}


class Checkpoint:
    execution_horizon = 2
    def __init__(self): self.seeds, self.resets, self.calls = [], 0, []
    def reset(self, seed): self.seeds.append(seed)
    def reset_episode(self): self.resets += 1
    def predict_chunk(self, observation, instruction):
        assert observation['agentview_image'].shape == (256, 256, 3)
        self.calls.append((observation['robot0_eef_pos'].copy(), instruction))
        # Distinguish lane and forward, including an unconsumed chunk tail.
        return np.full((4, 7), len(self.calls) / 10, np.float32) + np.arange(4, dtype=np.float32)[:, None] / 100


def test_original_float_rgb_recovered_exactly_before_declared_resize():
    batch = observations()
    result = native_observations(batch)
    pixels = np.arange(128 * 128 * 3, dtype=np.uint8).reshape(128, 128, 3)
    np.testing.assert_array_equal(result[0]['agentview_image'], pixels)
    np.testing.assert_array_equal(result[1]['robot0_eye_in_hand_image'], pixels[::-1])
    np.testing.assert_array_equal(result[1]['robot0_eef_pos'], batch['eef_pos'][1])
    result[1]['robot0_eef_pos'][0] = 99
    assert batch['eef_pos'][1, 0] == 3


def test_chunks_stay_in_their_lane_and_reset_does_not_reseed():
    checkpoint = Checkpoint(); policy = MetricPolicy(checkpoint, 'native prompt', 17)
    policy.reset()
    np.testing.assert_allclose(policy.get_action(observations())[:, 0], [.1, .2])
    np.testing.assert_allclose(policy.get_action(observations())[:, 0], [.11, .21])
    np.testing.assert_allclose(policy.get_action(observations())[:, 0], [.3, .4])
    policy.reset()  # Discard both remaining lane chunks; preserve model RNG.
    np.testing.assert_allclose(policy.get_action(observations())[:, 0], [.5, .6])
    assert checkpoint.seeds == [17] and checkpoint.resets == 2
    assert [p.tolist() for p, _ in checkpoint.calls] == [[0, 1, 2], [3, 4, 5]] * 3
    assert policy.summary()['model_forwards'] == 6


@pytest.mark.parametrize('fault', ['missing', 'black_fallback', 'shape', 'nan', 'interpolated', 'range', 'dtype'])
def test_invalid_sensor_batch_does_not_advance_model(fault):
    checkpoint = Checkpoint(); policy = MetricPolicy(checkpoint, 'native prompt', 17); policy.reset()
    batch = observations()
    if fault == 'missing': del batch['eye_in_hand_rgb']
    if fault == 'black_fallback': batch['eye_in_hand_rgb'] = None
    if fault == 'shape': batch['eef_pos'] = np.zeros((2, 6), np.float32)
    if fault == 'nan': batch['eef_pos'][1, 0] = np.nan
    if fault == 'interpolated': batch['agentview_rgb'][1, 0, 0, 0] = .12345
    if fault == 'range': batch['agentview_rgb'][1, 0, 0, 0] = 1.1
    if fault == 'dtype': batch['gripper_states'] = batch['gripper_states'].astype(np.float64)
    with pytest.raises(ValueError): policy.get_action(batch)
    assert not checkpoint.calls


def test_lane_count_may_change_only_at_native_reset():
    policy = MetricPolicy(Checkpoint(), 'native prompt', 17)
    with pytest.raises(ValueError, match='reset'): policy.get_action(observations())
    policy.reset(); policy.get_action(observations())
    with pytest.raises(ValueError, match='lane count'): policy.get_action(observations(1))
    policy.reset(); assert policy.get_action(observations(1)).shape == (1, 7)


def test_worker_binds_model_without_loading_physical_action_bridge(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(manual_seed=lambda seed: None))
    from local_platform.vla import libero_metric_worker as worker
    from local_platform.vla import policy as models
    checkpoint = Checkpoint(); checkpoint.manifest_sha256 = 'a' * 64
    seen = []
    monkeypatch.setattr(models, 'VLAPolicy', lambda config: (seen.append(config), checkpoint)[1])
    config = {'schema': 'libero-suite-policy.v1', 'vla_key': 'oft-libero10',
              'manifest_path': '/fixture/model.json', 'model_manifest_sha256': 'a' * 64,
              'instructions': {'task-a': 'native prompt', 'task-b': 'second prompt'},
              'seed': 19, 'boundary': worker.BOUNDARY}
    result = worker.create_policy(config)
    assert result.policy is checkpoint and checkpoint.seeds == [19]
    assert seen == [{'vla_key': 'oft-libero10', 'manifest_path': '/fixture/model.json'}]
    raw = native_observations(observations(1))[0]
    raw.update({name: np.repeat(np.repeat(raw[name], 2, axis=0), 2, axis=1)
                for name in ('agentview_image', 'robot0_eye_in_hand_image')})
    result.select_task('task-a'); result.reset(); result.get_action(raw)
    result.select_task('task-b')
    assert checkpoint.seeds == [19] and checkpoint.resets == 1
    # A new task cannot consume an old task's queued actions.
    with pytest.raises(ValueError, match='reset'):
        result.get_action(raw)
    assert len(checkpoint.calls) == 1
    result.reset(); result.get_action(raw)
    assert [text for _, text in checkpoint.calls] == ['native prompt', 'second prompt']
    with pytest.raises(KeyError): result.select_task('not-frozen')
    with pytest.raises(ValueError, match='manifest differs'):
        worker.create_policy({**config, 'model_manifest_sha256': 'b' * 64})
    assert checkpoint.seeds == [19]  # Failed identity did not reset model RNG.
    with pytest.raises(ValueError, match='configuration'):
        worker.create_policy({**config, 'seed': True})
    with pytest.raises(ValueError, match='instructions'):
        worker.create_policy({**config, 'instructions': {'task-a': ''}})


def test_model_history_resets_do_not_reseed_rngs():
    from local_platform.vla.pi05 import Adapter as Pi05
    from local_platform.vla.groot17 import Adapter as Groot
    from local_platform.vla.oft import Adapter as Oft
    key = object()
    pi = Pi05.__new__(Pi05)
    pi._policy = SimpleNamespace(_rng=key)
    calls = []
    groot = Groot.__new__(Groot)
    groot._policy = SimpleNamespace(reset=lambda: calls.append("history"))
    oft = Oft.__new__(Oft)
    before = np.random.get_state()
    pi.reset_episode()
    groot.reset_episode()
    oft.reset_episode()
    after = np.random.get_state()
    assert pi._policy._rng is key and calls == ["history"]
    assert before[0] == after[0] and before[2:] == after[2:]
    np.testing.assert_array_equal(before[1], after[1])


def test_metric_resize_preserves_orientation_source_tensors_and_raw_actions():
    batch = observations(1)
    batch['agentview_rgb'][:] = 0
    batch['agentview_rgb'][0, :, :64, :64] = np.array([255, 10, 20], np.float32)[:, None, None] / 255
    batch['eye_in_hand_rgb'] = batch['agentview_rgb'][:, :, ::-1].copy()
    before = {key: value.copy() for key, value in batch.items()}
    checkpoint = Checkpoint()
    seen = []
    raw_action = np.array([[.1, .2, .3, 0., 0., 0., .2]], np.float32)
    def predict(observation, instruction):
        seen.append(observation)
        return raw_action.copy()
    checkpoint.predict_chunk = predict
    policy = MetricPolicy(checkpoint, 'native prompt', 19)
    policy.reset()
    np.testing.assert_array_equal(policy.get_action(batch), raw_action)
    front, wrist = (seen[0][key] for key in ('agentview_image', 'robot0_eye_in_hand_image'))
    assert front.shape == wrist.shape == (256, 256, 3)
    np.testing.assert_array_equal(front[0, 0], [255, 10, 20])
    np.testing.assert_array_equal(front[-1, -1], [0, 0, 0])
    np.testing.assert_array_equal(wrist[-1, 0], [255, 10, 20])
    for key in batch:
        np.testing.assert_array_equal(batch[key], before[key])
