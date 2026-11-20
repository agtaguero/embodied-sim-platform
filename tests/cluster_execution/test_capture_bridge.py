import os
import sys
import threading
import time

import pytest

from local_platform.cluster_execution.session import CaptureSession, SessionConflict


SCRIPT = """import sys,json,time
from pathlib import Path
print(json.dumps({'ok':True,'steps':0}),flush=True)
steps=0
for line in sys.stdin:
 item=json.loads(line)
 if item.get('input',{}).get('delay'): time.sleep(5)
 if item['operation']=='finish' and Path('finish-delay').is_file():
  time.sleep(float(Path('finish-delay').read_text()))
 if item['operation']=='step': steps+=1
 print(json.dumps({'ok':True,'steps':steps}),flush=True)
 if item['operation']=='finish': break
"""


def session(tmp_path, **options):
    return CaptureSession([sys.executable, "-u", "-c", SCRIPT], cwd=tmp_path, environment=os.environ.copy(),
        session_id="capture-1", token="private-capture-token", timeout=.2, startup_timeout=5, **options)


def packet(sequence, operation="step", **inputs):
    result = {"session_id": "capture-1", "sequence": sequence, "operation": operation}
    if operation == "step":
        result["input"] = inputs
    return result


def test_duplicate_and_skipped_commands_never_advance_physics(tmp_path):
    value = session(tmp_path)
    try:
        assert value.command(packet(1))["response"]["steps"] == 1
        with pytest.raises(SessionConflict):
            value.command(packet(1))
        with pytest.raises(SessionConflict):
            value.command(packet(3))
        assert value.command(packet(2))["response"]["steps"] == 2
        assert value.command(packet(3, "finish"))["response"]["steps"] == 2
        assert value.process.poll() is not None
    finally:
        value.close()


def test_ambiguous_response_is_terminal_and_process_is_reaped(tmp_path):
    value = session(tmp_path)
    with pytest.raises(TimeoutError, match="ambiguous"):
        value.command(packet(1, delay=True))
    assert value.process.poll() is not None
    assert value.sequence == 1
    with pytest.raises(SessionConflict):
        value.command(packet(1))


def test_deadman_expiry_ends_capture_without_synthetic_steps(tmp_path):
    value = session(tmp_path, idle_seconds=.001)
    value.last_contact -= 1
    with pytest.raises(TimeoutError, match="heartbeat"):
        value.check_lifetime()
    assert value.sequence == 0
    assert value.process.poll() is not None


def test_monitor_preserves_a_slow_finish_and_the_exited_childs_pending_reply(tmp_path, monkeypatch):
    (tmp_path / "finish-delay").write_text("0.3")
    value = session(tmp_path)
    waiting, consume = threading.Event(), threading.Event()
    result = []
    receive = value._receive

    def hold_reply(timeout):
        waiting.set()
        assert consume.wait(5)
        return receive(timeout)

    monkeypatch.setattr(value, "_receive", hold_reply)
    thread = threading.Thread(target=lambda: result.append(value.command(packet(1, "finish"))))
    thread.start()
    try:
        assert waiting.wait(2)
        value.last_contact -= value.idle_seconds + 1
        value.check_lifetime()
        value.process.wait(timeout=2)
        value.last_contact = time.monotonic()
        value.check_lifetime()
        consume.set()
        thread.join(timeout=2)
        value.check_lifetime()
        assert result[0]["response"] == {"ok": True, "steps": 0}
        assert value.terminal and value.failure is None
    finally:
        consume.set()
        thread.join(timeout=2)
        value.close()


def test_finish_has_its_own_response_timeout_and_obeys_the_session_deadline(tmp_path):
    (tmp_path / "finish-delay").write_text("0.3")
    value = session(tmp_path)
    try:
        assert value.command(packet(1, "finish"))["response"]["ok"]
    finally:
        value.close()

    value = session(tmp_path)
    try:
        value.deadline = time.monotonic() + .1
        with pytest.raises(TimeoutError, match="ambiguous"):
            value.command(packet(1, "finish"))
        assert value.terminal and value.process.poll() is not None
    finally:
        value.close()


def test_cancel_interrupts_inflight_wait_without_waiting_for_timeout(tmp_path):
    value = session(tmp_path)
    value.timeout = 20
    failures = []
    def execute():
        try:
            value.command(packet(1, delay=True))
        except Exception as exc:
            failures.append(exc)
    thread = threading.Thread(target=execute)
    thread.start()
    deadline = time.monotonic() + 1
    while value.sequence == 0 and time.monotonic() < deadline:
        time.sleep(.005)
    started = time.monotonic()
    value.close()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert failures
    assert time.monotonic() - started < 2
    assert value.process.poll() is not None
