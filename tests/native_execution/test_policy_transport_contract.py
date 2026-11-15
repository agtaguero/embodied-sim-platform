"""Inject unreapable children without spawning processes or claiming model acceptance."""
import io
import signal
import subprocess
from types import SimpleNamespace

import pytest

from local_platform.native import policy_process as transport


IDENTITY = "a" * 64


class Profile(transport.JsonPolicyTransport):
    protocol = "test-policy.v1"
    max_packet = 4096
    forward_operations = frozenset({"predict"})

    def _validate_metadata(self, metadata):
        pass

    def _validate_state(self, state):
        pass


class Stream(io.BytesIO):
    def fileno(self):
        return 99


@pytest.fixture
def stuck_child(monkeypatch, tmp_path):
    """Both waits fail; poll never confirms an exit. Signals are only recorded."""
    signals, waits, spawned = [], [], []

    def wait(*, timeout):
        waits.append(timeout)
        raise subprocess.TimeoutExpired("synthetic-policy", timeout)

    child = SimpleNamespace(pid=123, stdin=Stream(), stdout=Stream(), poll=lambda: None, wait=wait)

    def spawn(command, **kwargs):
        spawned.append(command)
        child.stderr = kwargs["stderr"]
        return child

    monkeypatch.setattr(transport.subprocess, "Popen", spawn)
    monkeypatch.setattr(transport, "process_identity", lambda pid: {"pid": pid})
    monkeypatch.setattr(transport.os, "set_blocking", lambda *_: None)
    monkeypatch.setattr(transport.os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(transport.JsonPolicyTransport, "_exchange", lambda self, *_: {
        "protocol": self.protocol, "request_id": self._sequence, "identity_sha256": IDENTITY,
        "ok": True, "result": {},
    })

    def create(profile=Profile):
        return profile(["synthetic-policy"], IDENTITY, stderr_path=tmp_path / "policy.log")

    return SimpleNamespace(child=child, signals=signals, waits=waits, spawned=spawned, create=create)


def assert_closed_streams(fixture):
    assert fixture.child.stdin.closed and fixture.child.stdout.closed and fixture.child.stderr.closed
    assert fixture.child.poll() is None, "Closing the transport must not claim a confirmed process exit"


@pytest.mark.parametrize("missing", [
    "protocol", "max_packet", "forward_operations", "_validate_metadata", "_validate_state",
])
def test_incomplete_profile_is_rejected_before_spawning(stuck_child, missing):
    declarations = {name: value for name, value in vars(Profile).items()
                    if name != missing and name in {
                        "protocol", "max_packet", "forward_operations", "_validate_metadata", "_validate_state"}}
    incomplete = type("IncompleteProfile", (transport.JsonPolicyTransport,), declarations)
    with pytest.raises(TypeError, match=missing):
        stuck_child.create(incomplete)
    assert stuck_child.spawned == []


def test_explicit_close_reports_kill_timeout_and_closes_all_streams(stuck_child):
    policy = stuck_child.create()
    with pytest.raises(subprocess.TimeoutExpired) as failure:
        policy.close()
    assert failure.value is policy.cleanup_error
    assert stuck_child.waits == [1, 2]
    assert stuck_child.signals == [(123, signal.SIGTERM), (123, signal.SIGKILL)]
    assert_closed_streams(stuck_child)


@pytest.mark.parametrize("stage", ["handshake", "metadata"])
def test_startup_failure_survives_kill_timeout(stuck_child, monkeypatch, caplog, stage):
    original = transport.PolicyError("original startup failure")

    def fail(*_):
        raise original

    monkeypatch.setattr(Profile, "_exchange" if stage == "handshake" else "_validate_metadata", fail)
    with pytest.raises(transport.PolicyError) as failure:
        stuck_child.create()
    assert failure.value is original
    assert "Policy cleanup failed" in caplog.text
    assert_closed_streams(stuck_child)


@pytest.mark.parametrize("error_type", [transport.PolicyTimeout, ValueError, KeyboardInterrupt])
def test_request_failure_survives_kill_timeout_and_cannot_replay(stuck_child, monkeypatch, error_type):
    policy = stuck_child.create()
    original = error_type("original request failure")
    calls = []

    def fail(*_):
        calls.append(1)
        raise original

    monkeypatch.setattr(policy, "_exchange", fail)
    expected = transport.PolicyError if error_type is ValueError else error_type
    with pytest.raises(expected) as failure:
        policy.prepare_case(task="test")
    assert (failure.value.__cause__ if error_type is ValueError else failure.value) is original
    assert isinstance(policy.cleanup_error, subprocess.TimeoutExpired)
    with pytest.raises(transport.PolicyError, match="closed"):
        policy.prepare_case(task="test")
    assert calls == [1]
    assert_closed_streams(stuck_child)


@pytest.mark.parametrize("operation, result, message", [
    ("reset", {}, "Invalid reset RNG evidence"),
    ("reset", {"rng": {"implementation": "threefry2x32", "key_data": [0, 0]}, "reseeded": True},
     "Episode reset changed"),
    ("export_state", {}, "Invalid worker RNG state"),
    ("restore_state", {}, "Worker did not restore"),
])
def test_state_validation_failure_survives_kill_timeout(stuck_child, monkeypatch, operation, result, message):
    policy = stuck_child.create()
    monkeypatch.setattr(policy, "_request", lambda *_: result)
    arguments = ({"forward_count": 0, "rng": {}},) if operation == "restore_state" else ()
    with pytest.raises(transport.PolicyError, match=message):
        getattr(policy, operation)(*arguments)
    assert isinstance(policy.cleanup_error, subprocess.TimeoutExpired)
    assert_closed_streams(stuck_child)


@pytest.mark.parametrize("primary_error", [RuntimeError("context failure"), KeyboardInterrupt()])
def test_context_failure_survives_kill_timeout(stuck_child, primary_error):
    policy = stuck_child.create()
    with pytest.raises(type(primary_error)) as failure:
        with policy:
            raise primary_error
    assert failure.value is primary_error
    assert isinstance(policy.cleanup_error, subprocess.TimeoutExpired)
    assert_closed_streams(stuck_child)


def test_normal_context_exit_reports_kill_timeout(stuck_child):
    policy = stuck_child.create()
    with pytest.raises(subprocess.TimeoutExpired):
        with policy:
            pass
    assert_closed_streams(stuck_child)


@pytest.mark.parametrize("profile_name", ["robotwin", "robocasa"])
def test_profile_forward_validation_preserves_failure(stuck_child, monkeypatch, profile_name):
    if profile_name == "robotwin":
        from local_platform.robotwin_execution import policy as module
    else:
        from local_platform.robocasa_execution import process as module
    monkeypatch.setattr(module.JsonPolicyProcess, "_validate_metadata", lambda *_: None)
    monkeypatch.setattr(module, "encode_observation", lambda *_: {})
    policy = stuck_child.create(module.JsonPolicyProcess)
    with pytest.raises(transport.PolicyError, match="Invalid native policy forward") as failure:
        policy.predict_chunk({})
    assert isinstance(failure.value.__cause__, KeyError)
    assert isinstance(policy.cleanup_error, subprocess.TimeoutExpired)
    assert_closed_streams(stuck_child)


def test_stream_close_failure_does_not_skip_other_streams(stuck_child, monkeypatch):
    policy = stuck_child.create()

    def fail_close():
        io.BytesIO.close(stuck_child.child.stdout)
        raise OSError("stdout close failed")

    monkeypatch.setattr(stuck_child.child.stdout, "close", fail_close)
    with pytest.raises(OSError, match="stdout close failed"):
        policy.close()
    assert_closed_streams(stuck_child)
