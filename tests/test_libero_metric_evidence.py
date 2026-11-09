"""Recording observes native success and preserves failures without fallback."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.protocol_execution import metric_evidence as evidence


@pytest.mark.parametrize('close_error', [False, True])
def test_failed_native_call_closes_environment_and_marks_recording_partial(tmp_path, monkeypatch, close_error):
    events = []
    class Media:
        def __init__(self, path, **kwargs): assert kwargs['outer_run_id'] == 'owned-run'
        def capture(self, *args, **kwargs): pass
        def finish(self, *, complete): events.append(('media', complete)); return {'partial': not complete}
    monkeypatch.setattr(evidence, 'EpisodeMedia', Media)
    class Vector:
        def __init__(self, factories): pass
        def reset(self): pass
        def set_init_state(self, states): return None
        def close(self):
            events.append(('close', True))
            if close_error: raise RuntimeError('secondary cleanup failure')
    metric = NS(DummyVectorEnv=Vector, SubprocVectorEnv=Vector)
    def evaluate(*args, **kwargs):
        vector = metric.DummyVectorEnv([lambda: None])
        vector.reset(); vector.set_init_state(np.zeros((1, 4)))
        raise RuntimeError('original native step failure')
    metric.evaluate_one_task_success = evaluate
    monkeypatch.setattr(evidence, 'load_metric', lambda _: metric)
    cfg = NS(eval=NS(n_eval=1, use_mp=False), data=NS(img_w=128, img_h=128))
    with pytest.raises(RuntimeError, match='original native step failure') as error:
        evidence.evaluate_metric('/fixture', cfg, None, None, 0, None, tmp_path, run_id='owned-run')
    assert events == [('close', True), ('media', False)]
    assert metric.DummyVectorEnv is Vector and metric.SubprocVectorEnv is Vector
    if close_error: assert str(error.value.__cause__) == 'secondary cleanup failure'


def test_missing_vector_lane_is_rejected_without_synthetic_observation(tmp_path):
    vector = NS(reset=lambda: None, set_init_state=lambda _: None,
                step=lambda _: ([{}], [0], [False], [{}]), close=lambda: None)
    recorder = evidence.VectorEvidence(vector, 2, 2, tmp_path, capture=False, width=128, height=128, run_id='fixture')
    recorder.reset()
    with pytest.raises(ValueError, match='initial-state batch'): recorder.set_init_state(np.zeros((1, 3)))
    recorder.set_init_state(np.zeros((2, 3)))
    with pytest.raises(ValueError, match='all vector lanes'): recorder.step(np.zeros((2, 7)))
    recorder.close(complete=False)


def test_parallel_entry_rejects_inherited_fork_before_native_import(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence.multiprocessing, 'get_start_method', lambda **_: 'fork')
    cfg = NS(eval=NS(use_mp=True))
    with pytest.raises(ValueError, match='spawn start method'):
        evidence.evaluate_metric('/not-imported', cfg, None, None, 0, None, tmp_path, run_id='fixture')
