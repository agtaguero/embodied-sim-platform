"""Resource pressure queues execution while the control plane remains readable."""
from concurrent.futures import ThreadPoolExecutor
import json
import time

import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.execution_capacity.admission_gate import AdmissionGate


def write_gate(path, allowed, **extra):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(dict(monotonic=time.monotonic(), allowed=allowed,
                                   reason='GPU occupied', **extra)))
    temp.replace(path)


@pytest.fixture
def gate_path(tmp_path, monkeypatch):
    path = tmp_path / 'guard.json'
    monkeypatch.setenv('SIM_PLATFORM_EXECUTION_GATE', str(path))
    return path


def test_default_is_unchanged(monkeypatch):
    monkeypatch.delenv('SIM_PLATFORM_EXECUTION_GATE', raising=False)
    assert AdmissionGate().snapshot() == {'enabled': False, 'allowed': True, 'reason': None}


@pytest.mark.parametrize('payload', [None, 'invalid', '[]', '{}',
    '{"monotonic":NaN,"allowed":true}',
    json.dumps({'monotonic': 10**309, 'allowed': True}),
    json.dumps({'monotonic': 0, 'allowed': True}),
    json.dumps({'monotonic': 101, 'allowed': True}),
    json.dumps({'monotonic': 100, 'allowed': 'true'})],
    ids=['missing', 'invalid-json', 'array', 'empty', 'nonfinite', 'oversized', 'stale', 'future', 'invalid-decision'])
def test_missing_malformed_stale_future_gate_blocks(gate_path, payload, monkeypatch):
    monkeypatch.setattr(time, 'monotonic', lambda: 100.0)
    if payload is not None:
        gate_path.write_text(payload)
    assert AdmissionGate().snapshot()['allowed'] is False


def test_expiration_uses_monotonic_time(gate_path, monkeypatch):
    write_gate(gate_path, True)
    stamp = json.loads(gate_path.read_text())['monotonic']
    monkeypatch.setattr('local_platform.execution_capacity.admission_gate.time.monotonic', lambda: stamp + 11)
    assert not AdmissionGate().snapshot()['allowed']


def test_pause_retains_active_lease_and_fifo_queue_then_resumes(gate_path, tmp_path):
    write_gate(gate_path, True)
    capacity = ExecutionCapacity(tmp_path / 'data').start()
    first = capacity.claim('generation', 'active', timeout=0)
    try:
        write_gate(gate_path, False)
        first.assert_current()  # Host guard owns stopping resource-consuming workers.
        assert capacity.snapshot()['status'] == 'paused'
        first.release()
        with ThreadPoolExecutor() as pool:
            waiting = pool.submit(capacity.claim, 'generation', 'next', timeout=3)
            deadline = time.monotonic() + 2
            while capacity.snapshot()['waiting_count'] != 1 and time.monotonic() < deadline:
                time.sleep(.01)
            assert capacity.snapshot()['waiting_count'] == 1
            assert capacity.snapshot()['active_count'] == 0 and not waiting.done()
            write_gate(gate_path, True)
            lease = waiting.result(2)
            assert lease is not None
            lease.release()
        assert capacity.snapshot()['accepting']
    finally:
        capacity.close()


def test_blocked_claim_can_cancel_without_stopping_control_plane(gate_path, tmp_path):
    capacity = ExecutionCapacity(tmp_path / 'data').start()
    try:
        assert capacity.claim('generation', 'timeout', timeout=.01) is None
        assert capacity.claim('generation', 'cancel', cancel=lambda: True) is None
        assert capacity.snapshot()['waiting_count'] == 0
        assert capacity.configure(2)['cpu_slots'] == 2
    finally:
        capacity.close()
