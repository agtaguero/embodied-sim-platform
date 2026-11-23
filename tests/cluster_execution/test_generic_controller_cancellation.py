"""The controller cancellation barrier wins over late generic Pod results."""
import threading
from types import SimpleNamespace

import pytest

from local_platform.runs.cluster import MemoryRunStore
from local_platform.cluster_execution.models import ClusterExecutionError
from local_platform.runs.manager import Manager


@pytest.mark.parametrize('cancel_at', ['before_begin', 'after_begin', 'before_publication', None])
def test_generic_dispatch_preserves_cancellation_at_submission_and_publication(tmp_path, monkeypatch, cancel_at):
    profile = SimpleNamespace(id='cpu', image='image@sha256:' + 'a' * 64, sha256='b' * 64)
    identity = dict(image_digest=profile.image, profile_sha256=profile.sha256,
                    preflight_attempt_id='preflight', preflight_result_sha256='c' * 64)
    run = dict(id='run-1', status='queued', episodes=1, capture_mode='none',
               purpose='environment_smoke_test', execution_binding={'cluster': identity})
    states, events = [], []
    manager = Manager.__new__(Manager)
    manager.directory, manager.proc_lock, manager.stop = tmp_path, threading.RLock(), threading.Event()
    manager.processes, manager.policy_processes, manager.executing = {}, {}, set()
    manager.store = MemoryRunStore(run, SimpleNamespace(output=tmp_path, log_bytes=65536,
        check=lambda: None, report=lambda value: states.append(value['phase'])))
    receipt = dict(state='succeeded', cleanup_complete=True, result_sha256=identity['preflight_result_sha256'])
    manager.cluster_execution = SimpleNamespace(profile_for=lambda *a, **k: profile,
        executor=SimpleNamespace(store=SimpleNamespace(get=lambda _: receipt, list=lambda: [])))
    handle = SimpleNamespace(attempt_id='attempt-1', attempt={'cleanup_complete': True},
        cancel=lambda: events.append('remote_cancel'), cleanup_inputs=lambda: events.append('cleanup'),
        assert_current=lambda **_: events.append('fence'))
    def wait(*, cancelled):
        if cancelled():
            raise ClusterExecutionError('Attempt cancelled')
        from tests.cluster_execution.sealed_result import worker_result
        return worker_result({'run': {'result': {'checked': True}}}, handle=handle,
                             pin=SimpleNamespace(close=lambda: events.append('closed')))
    handle.wait = wait
    class Runner:
        def __init__(self, _cluster):
            pass
        def begin(self, *args, **kwargs):
            events.append('begin')
            if cancel_at == 'after_begin':
                manager.cancel(run['id'])
            return handle
    def validate(*args):
        if cancel_at == 'before_publication':
            manager.cancel(run['id'])
    monkeypatch.setattr('local_platform.cluster_execution.runner.RemoteWorkerRunner', Runner)
    monkeypatch.setattr('local_platform.runs.manager.validate_worker_result', validate)
    if cancel_at == 'before_begin':
        manager.cancel(run['id'])
    manager._dispatch_run(run['id'])
    current = manager.store.get(run['id'])
    if cancel_at:
        assert current['status'] == 'cancelled'
        assert 'result' not in current and 'succeeded' not in states and 'failed' not in states
        if cancel_at in {'before_begin', 'after_begin'}:
            assert 'running' not in states
        if cancel_at == 'before_begin':
            assert not events
        else:
            assert events[-1] == 'cleanup'
        if cancel_at == 'after_begin':
            assert 'remote_cancel' in events
    else:
        assert current['status'] == 'succeeded' and current['result'] == {'checked': True}
        assert events == ['begin', 'fence', 'closed', 'cleanup']
    if cancel_at == 'before_publication':
        assert events[-2:] == ['closed', 'cleanup']
    assert not manager.executing
