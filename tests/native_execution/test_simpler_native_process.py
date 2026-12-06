"""Real process ownership checks; fixtures never grant native model admission."""
import json
from pathlib import Path
import sys

import pytest

from local_platform.native.processes import _live_group
from local_platform.native import rpc_invocation as supervisor
from local_platform.simpler_execution import process as module
from local_platform.simpler_execution.native import TABLE_TASKS


@pytest.fixture
def spec(tmp_path):
    return {"project": str(Path(__file__).resolve().parents[2]), "cwd": str(tmp_path / "attempt"),
            "configuration": {"task": TABLE_TASKS[0], "checkpoint_id": "octo-small", "init_rng": 2, "episodes": 1}}


def stopped(spec):
    value = json.loads((Path(spec["cwd"]) / "processes.json").read_text())
    assert not value["pending_gates"]
    assert all(not _live_group(row) for row in value["processes"])
    return value


def fixture_commands(monkeypatch, mode="success"):
    original = module.prepare_workspace
    def prepare(spec, socket_path):
        value = original(spec, socket_path)
        policy = """
import json, os, socket, sys, time
from pathlib import Path
endpoint, ready, identity, mode = sys.argv[1:]
assert sys.flags.no_user_site and 'PYTHONHOME' not in os.environ and 'PYTHONUSERBASE' not in os.environ
if mode == 'early_exit': raise SystemExit(3)
if mode == 'startup_timeout': time.sleep(60)
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(endpoint); s.listen(1)
value = {'schema':'native-policy-ready.v1', 'pid':os.getpid(), 'identity':identity, 'socket':endpoint}
if mode == 'wrong_identity': value['identity'] = 'wrong'
p = Path(ready); tmp = p.with_suffix('.tmp'); tmp.write_text(json.dumps(value)); tmp.replace(p)
c, _ = s.accept()
if mode == 'log': print('x'*8192, flush=True)
if mode in ('timeout','log'): time.sleep(60)
if mode == 'policy_failure': raise SystemExit(4)
c.close(); s.close()
"""
        engine = "import socket,sys;s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.connect(sys.argv[1]);s.recv(1);s.close()"
        if mode == "engine_failure":
            engine = "raise SystemExit(7)"
        value["policy_argv"] = [sys.executable, "-u", "-c", policy, str(socket_path),
                                str(Path(spec["cwd"]) / "policy-ready.json"), value["policy_identity"], mode]
        value["argv"] = [sys.executable, "-u", "-c", engine, str(socket_path)]
        return value
    monkeypatch.setattr(module, "prepare_workspace", prepare)


def test_completed_processes_are_reaped_before_collecting(spec, monkeypatch):
    monkeypatch.setenv('PYTHONHOME', '/fixture/foreign-interpreter')
    monkeypatch.setenv('PYTHONUSERBASE', '/fixture/foreign-packages')
    fixture_commands(monkeypatch)
    def collect(value, *, exit_code):
        assert exit_code == 0 and len(stopped(value)["processes"]) == 2
        return {"status": "completed", "execution_errors": 0}
    monkeypatch.setattr(module, "collect", collect)
    phases = []
    result = module.execute(spec, phase=phases.append, ownership={"run_id": "fixture"})
    assert result["status"] == "completed" and result["cleanup_complete"]
    assert result["policy_returncode"] == result["native_returncode"] == 0
    assert phases == ["loading_policy", "evaluating", "cleaning_up", "finished"]
    assert stopped(spec)["context"] == {"run_id": "fixture"}


def test_paired_result_is_collected_after_confirmed_reclamation(spec, monkeypatch):
    import socket
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from local_platform.libero_execution import paired
    from local_platform.native.policy_rpc import receive, send

    fixture_commands(monkeypatch)
    envelope = {"request_sha256": "a" * 64, "deadline_seconds": 4,
                "profile_snapshot": {"budgets": {"startup_seconds": 2, "termination_seconds": .4}}}
    with tempfile.TemporaryDirectory() as ipc, socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(1) as pool:
        path = Path(ipc) / "control.sock"
        marker = path.with_suffix(".reclaimed")
        monkeypatch.setattr(paired, "CONTROL", path)
        listener.bind(str(path))
        listener.listen(1)
        client = paired.SimulatorClient(envelope, "test-pod", stop=Event())
        client.socket_directory = ipc

        def companion():
            with listener.accept()[0] as peer:
                peer.settimeout(5)
                while True:
                    request = receive(peer)
                    method = request["method"]
                    if method == "stop":
                        assert peer.recv(1) == b""  # The cleanup acknowledgement was lost.
                        marker.write_text(client.channel)
                        return
                    if method == "start":
                        with socket.socket(socket.AF_UNIX) as policy:
                            policy.connect(request["args"][2])
                    else:
                        assert method == "poll"
                    reply = {key: request[key] for key in ("protocol", "identity", "sequence")}
                    send(peer, {**reply, "ok": True, "result": 0})

        def collect(value, *, exit_code):
            assert marker.read_text() == client.channel and exit_code == 0
            return {"status": "completed"}

        future = pool.submit(companion)
        monkeypatch.setattr(module, "collect", collect)
        result = module.execute({**spec, "ffmpeg": {}}, simulator=client)
        future.result(timeout=5)
        assert result["status"] == "completed" and result["cleanup_complete"]
        client.finish()
    assert len(stopped(spec)["processes"]) == 1


@pytest.mark.parametrize("mode", ["early_exit", "startup_timeout", "wrong_identity", "timeout", "log", "policy_failure", "engine_failure"])
def test_operational_failures_do_not_create_task_failures(spec, monkeypatch, mode):
    fixture_commands(monkeypatch, mode)
    result = module.execute(spec, wall_seconds=1 if mode == "timeout" else 5, startup_seconds=1, log_bytes=1024)
    assert result["status"] == "failed" and result["completed_cases"] == 0 and result["cases"] == []
    assert result["execution_errors"] == 1 and result["stop_reason"] and result["cleanup_complete"]
    stopped(spec)


@pytest.mark.parametrize("when,children", [("loading_policy", 0), ("evaluating", 1)])
def test_cancellation_before_launch_and_after_policy_readiness(spec, monkeypatch, when, children):
    fixture_commands(monkeypatch)
    cancel = False
    def phase(value):
        nonlocal cancel
        cancel |= value == when
    result = module.execute(spec, phase=phase, cancelled=lambda: cancel)
    assert result["status"] == "cancelled" and result["execution_errors"] == 0
    assert len(stopped(spec)["processes"]) == children


def test_cleanup_error_propagates_and_prevents_capacity_release(spec, monkeypatch):
    fixture_commands(monkeypatch)
    original = supervisor.OwnedProcesses
    class BrokenCleanup(original):
        def close(self):
            super().close()
            raise OSError("fixture cleanup identity error")
    monkeypatch.setattr(supervisor, "OwnedProcesses", BrokenCleanup)
    with pytest.raises(OSError, match="cleanup identity"):
        module.execute(spec)
    stopped(spec)


def test_missing_result_after_zero_exit_is_failed(spec, monkeypatch):
    fixture_commands(monkeypatch)
    result = module.execute(spec)
    assert result["status"] == "failed" and result["execution_errors"] == 1
    assert result["cases"] == [] and "native-result.json" in result["stop_reason"]
