"""Real process supervision with synthetic TCP and result fixtures, without GPU."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from local_platform.native.processes import _live_group
from local_platform.robodojo.contracts import sealed
from local_platform.robodojo.process import execute, listening


@pytest.fixture
def invocation(tmp_path):
    source = tmp_path / "source"
    for name in ("src", "env_cfg", "XPolicyLab", "env", "task", "utils"):
        (source / name).mkdir(parents=True)
    shell = source / "scripts/eval_policy.sh"
    shell.parent.mkdir()
    shell.write_text('export CUDA_VISIBLE_DEVICES="${device_id}"\npython -u src/eval_client/main.py "$@"\n')
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "scripts/eval_policy.sh"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "fixed shell"], check=True)
    output = tmp_path / "invocation"
    result = output / "results"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    policy = [sys.executable, "-u", "-c", """import socket,sys,time
s=socket.socket()
s.bind(('127.0.0.1',int(sys.argv[1])))
s.listen()
print('ready',flush=True)
time.sleep(60)
""", str(port)]
    native = {"eval_time": 1, "success_rate": 1, "score": 100,
              "details": {"0": {"layout_id": 0, "success": True, "score": 1}}}
    engine = [sys.executable, "-c", """from pathlib import Path
import sys
out=Path(sys.argv[1]); out.mkdir()
(out/'_result.json').write_text(sys.argv[2])
""", str(result), json.dumps(native)]
    spec = {"cwd": str(output), "source": str(source), "argv": engine,
            "result_directory": str(result), "requested_cases": 1, "configuration_id": "stack_bowls",
            "eval_seed": 0, "run_id": "fixture", "budget_kind": "custom"}
    inventory = sealed({"provenance": "verified_remote_inventory", "configuration_id": "stack_bowls",
                        "eval_seed": 0, "candidates": [
                            {"layout_id": 0, "relative_path": "Assets/layout_0.json", "sha256": "0" * 64}]})
    return spec, policy, inventory, port


def run(invocation, **kwargs):
    spec, policy, inventory, port = invocation
    return execute(spec, policy, inventory, policy_port=port, wall_seconds=10, **kwargs)


def assert_reaped(spec):
    registry = json.loads((Path(spec["cwd"]) / "processes.json").read_text())
    assert not registry["pending_gates"]
    assert all(not _live_group(row) for row in registry["processes"])
    return registry


def test_completed_native_process_keeps_missing_video_explicit(invocation):
    phases = []
    result = run(invocation, phase=phases.append)
    assert result["status"] == "completed" and result["successes"] == 1
    assert result["cleanup_complete"] and not result["video_files_complete"]
    assert result["execution_errors"]["count"] == 0
    assert phases == ["loading_policy", "evaluating", "cleaning_up", "finished"]
    assert len(assert_reaped(invocation[0])["processes"]) == 2


def test_cancel_after_policy_load_prevents_engine_start(invocation):
    cancelled = False

    def phase(value):
        nonlocal cancelled
        cancelled = value == "evaluating" or cancelled

    result = run(invocation, cancelled=lambda: cancelled, phase=phase)
    assert result["status"] == "cancelled" and result["task_failures"] == 0
    assert result["evaluated_cases"] == 0 and result["execution_errors"]["count"] == 0
    assert len(assert_reaped(invocation[0])["processes"]) == 1


@pytest.mark.parametrize("mode, reason", [("exit", "Policy server exited"),
                                          ("hang", "startup budget"), ("log", "log budget")])
def test_operational_errors_are_not_task_failures(invocation, mode, reason):
    code = {"exit": "raise SystemExit(3)", "hang": "import time; time.sleep(60)",
            "log": "import time; print('x'*4096,flush=True); time.sleep(60)"}[mode]
    invocation[1][:] = [sys.executable, "-u", "-c", code]
    # The hang case exercises the deadline. Other cases wait for the real child diagnostic.
    result = run(invocation, startup_seconds=1 if mode == "hang" else 5, log_bytes=1024)
    assert result["status"] == "execution_failed" and result["task_failures"] == 0
    assert reason in result["stop_reason"] and result["cleanup_complete"]
    assert len(assert_reaped(invocation[0])["processes"]) == 1


@pytest.mark.parametrize("exits,reason", [(True, "Policy server exited (code=3)"),
                                         (False, "socket ownership: permission denied")])
def test_unreadable_policy_socket_never_starts_evaluator(invocation, monkeypatch, exits, reason):
    from local_platform.robodojo import process

    observed = Path(invocation[0]["cwd"]) / "readiness-observed"
    if exits:
        invocation[1][:] = [sys.executable, "-c", """import sys, time
from pathlib import Path
while not Path(sys.argv[1]).exists():
    time.sleep(.01)
raise SystemExit(3)
""", str(observed)]

    def denied(pid, port):
        observed.touch()
        raise PermissionError("policy descriptors unavailable")

    monkeypatch.setattr(process, "listening", denied)
    result = run(invocation, startup_seconds=2)
    assert observed.exists() and result["status"] == "execution_failed"
    assert reason in result["stop_reason"] and result["cleanup_complete"]
    assert result["evaluated_cases"] == result["task_failures"] == 0
    assert len(assert_reaped(invocation[0])["processes"]) == 1


def test_callback_failure_still_cleans_processes(invocation):
    def phase(value):
        if value == "cleaning_up":
            raise OSError("synthetic progress storage failure")

    with pytest.raises(OSError, match="progress storage"):
        run(invocation, phase=phase)
    assert len(assert_reaped(invocation[0])["processes"]) == 2


def test_native_startup_exit_is_reported_even_without_upstream_exception_marker(invocation):
    invocation[0]["argv"] = [sys.executable, "-u", "-c", "print('fixture bootstrap error'); raise SystemExit(3)"]
    result = run(invocation)
    assert result["status"] == "execution_failed" and result["execution_errors"]["count"] == 1
    assert "code=3" in result["stop_reason"] and "fixture bootstrap error" in result["stop_reason"]
    assert result["task_failures"] == 0 and result["evaluated_cases"] == 0
    assert_reaped(invocation[0])


def test_native_traceback_with_zero_exit_is_an_execution_error(invocation):
    # Kit can shut down normally after its Python entrypoint raises.
    invocation[0]["argv"] = [sys.executable, "-u", "-c", """import traceback
try:
    raise FileNotFoundError('curobo.yml')
except FileNotFoundError:
    traceback.print_exc()
"""]
    result = run(invocation)
    assert result["status"] == "execution_failed"
    assert result["execution_errors"] == {"count": 1, "examples": ["FileNotFoundError: curobo.yml"]}
    assert result["task_failures"] == 0 and result["evaluated_cases"] == 0
    assert_reaped(invocation[0])


def test_readiness_requires_socket_ownership():
    # A service manager parent may deny /proc inspection. Use an owned child
    # that stays alive until this context closes its stdin, without a socket.
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                          stdin=subprocess.PIPE) as unrelated:
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            assert unrelated.poll() is None
            assert listening(os.getpid(), port)
            assert not listening(unrelated.pid, port)
            assert not listening(2**31 - 1, port)


@pytest.mark.parametrize("first_action", [True, False])
def test_completed_peer_run_reports_final_logs_and_checks_first_action(invocation, first_action):
    from types import SimpleNamespace

    output = Path(invocation[0]["cwd"])
    policy_log = output / "policy.log"

    def call(method, *args):
        if method == "start":
            policy_log.write_bytes(b"ready\n")
            if first_action:
                (output / "first-action.json").write_text('{"step": 0}')
        return True

    def finish():
        with policy_log.open("ab") as log:
            log.write(b"shutdown\n")

    peer = SimpleNamespace(rpc=SimpleNamespace(call=call), finish=finish)
    result = run(invocation, peer=peer, remote={"model_id": "fixed"})
    assert policy_log.read_bytes() == b"ready\nshutdown\n"
    assert result["logs"]["policy"]["size_bytes"] == policy_log.stat().st_size
    assert result["cleanup_complete"] and result["successes"] == 1 and result["cases"][0]["success"]
    if first_action:
        assert result["status"] == "completed" and result["first_action"] == {"step": 0}
    else:
        assert result["status"] == "execution_failed"
        assert result["execution_errors"]["count"] == 1 and "first-action" in result["stop_reason"]
