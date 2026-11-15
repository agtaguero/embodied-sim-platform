"""The diagnostic must compare values, not object-array pointer addresses."""
from pathlib import Path
import runpy

import numpy as np


DIAGNOSTIC = runpy.run_path(str(Path(__file__).resolve().parents[2]
                              / 'scripts/validation/validate_libero_metric_parity.py'))


def test_independent_object_arrays_compare_nested_values():
    def observations():
        value = np.empty((2, 1), dtype=object)
        for lane in range(2):
            value[lane, 0] = {'state': np.array([lane, .25], dtype=np.float64),
                              'image': np.full((2, 2, 3), lane, dtype=np.uint8)}
        return value

    left, right = observations(), observations()
    fingerprint = DIAGNOSTIC['fingerprint']
    assert fingerprint(left) == fingerprint(right)
    right[1, 0]['state'][1] = .5
    assert fingerprint(left) != fingerprint(right)
    assert fingerprint(left)['shape'] == [2, 1]


def test_trace_preserves_native_arguments_results_and_call_count():
    actions = np.zeros((2, 7), dtype=np.float32)
    transition = ([{'image': np.zeros((2, 2, 3), dtype=np.uint8)}] * 2,
                  np.zeros(2), np.array([False, True]), [{}, {}])
    calls = []

    class Environment:
        def step(self, value):
            assert value is actions
            calls.append('step')
            return transition

    events = []
    vector = DIAGNOSTIC['TraceVector'](Environment(), events)
    assert vector.step(actions) is transition
    assert calls == ['step']
    assert len(events) == 1
    assert events[0]['result'][2]['dtype'] == 'bool'
