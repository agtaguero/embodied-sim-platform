"""Algorithm adapter for LIBERO's unchanged metric.py tensor boundary.

Native ObsUtils supplies float32 CHW RGB and named state batches. Restore the
exact uint8 pixels, then apply the declared model-side 128 -> 256 resize. The
benchmark still owns camera rendering, environment batching and all resets.
The registered checkpoint adapters have no cross-call observation history;
only their model RNG and each vector lane's action queue persist here.
"""
from collections import deque

import numpy as np

RGB_FIELDS = {'agentview_rgb': 'agentview_image', 'eye_in_hand_rgb': 'robot0_eye_in_hand_image'}
STATE_FIELDS = {'eef_pos': ('robot0_eef_pos', 3), 'eef_quat': ('robot0_eef_quat', 4),
                'gripper_states': ('robot0_gripper_qpos', 2), 'joint_states': (None, 7)}
BOUNDARY = 'libero-metric-obsutils-v1'


def resize_benchmark_rgb(pixels):
    """Declared checkpoint preprocessing; native camera rendering stays at 128."""
    from PIL import Image
    if not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8 or pixels.shape != (128, 128, 3):
        raise ValueError("Benchmark checkpoint requires native 128 RGB pixels")
    return np.array(Image.fromarray(pixels).resize((256, 256), Image.Resampling.BILINEAR), copy=True)


def native_observations(observations):
    """Reject missing or incompatible sensors before advancing any model RNG."""
    if not isinstance(observations, dict) or set(observations) != set(RGB_FIELDS) | set(STATE_FIELDS):
        raise ValueError('Native LIBERO metric observations require both cameras and all declared state fields')
    batch = observations['eef_pos']
    if not isinstance(batch, np.ndarray) or batch.ndim != 2 or not 1 <= batch.shape[0] <= 20:
        raise ValueError('Native LIBERO metric batch must contain 1..20 vector lanes')
    count = batch.shape[0]
    for key, value in observations.items():
        shape = (count, 3, 128, 128) if key in RGB_FIELDS else (count, STATE_FIELDS[key][1])
        if not isinstance(value, np.ndarray) or value.dtype != np.float32 or value.shape != shape or not np.isfinite(value).all():
            raise ValueError('Native LIBERO metric tensor differs: ' + key)
    restored = {}
    for key, name in RGB_FIELDS.items():
        value = observations[key]
        pixels = np.rint(value * 255)
        if (np.any(value < 0) or np.any(value > 1)
                or not np.allclose(value, pixels / 255, rtol=0, atol=1e-7)):
            raise ValueError('Native RGB must be the lossless ObsUtils normalization of uint8 pixels')
        restored[name] = pixels.astype(np.uint8).transpose(0, 2, 3, 1)
    return [{**{name: value[index].copy() for name, value in restored.items()},
             **{name: observations[key][index].copy() for key, (name, _) in STATE_FIELDS.items() if name}}
            for index in range(count)]


class MetricPolicy:
    """One shared model RNG; inference visits vector lanes in native index order.

    This declares the algorithm's batching, not equivalence to a model author's
    separate evaluation recipe. No policy calls are skipped for already-done
    lanes: the native evaluator owns which lanes it continues stepping.
    """
    def __init__(self, policy, instruction, seed):
        self.set_instruction(instruction)
        self.policy = policy
        self.queues = []
        self.resets = self.action_batches = self.forwards = 0
        policy.reset(seed)

    def set_instruction(self, instruction):
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError('A frozen native task instruction is required')
        self.instruction = instruction

    def reset(self):
        self.queues = []
        self.policy.reset_episode()
        self.resets += 1

    def get_action(self, observations):
        prepared = native_observations(observations)
        if not self.resets:
            raise ValueError('Native algorithm reset is required before the first action')
        if not self.queues:
            self.queues = [deque() for _ in prepared]
        if len(self.queues) != len(prepared):
            raise ValueError('Native vector lane count changed without an algorithm reset')
        actions = []
        for queue, observation in zip(self.queues, prepared):
            if not queue:
                checkpoint_input = {**observation, **{name: resize_benchmark_rgb(observation[name])
                                                     for name in RGB_FIELDS.values()}}
                chunk = self.policy.predict_chunk(checkpoint_input, self.instruction)
                queue.extend(chunk[:self.policy.execution_horizon])
                self.forwards += 1
            actions.append(queue.popleft())
        self.action_batches += 1
        return np.stack(actions)

    def summary(self):
        return {'boundary': BOUNDARY, 'algorithm_resets': self.resets,
                'action_batches': self.action_batches, 'model_forwards': self.forwards,
                'inference_order': 'native_vector_lane_index', 'policy_seeded_once': True}
