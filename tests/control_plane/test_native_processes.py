"""Real Linux process cleanup with synthetic commands; no model or simulator."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from local_platform.native.processes import OwnedProcesses, _live_group, process_identity, reap_owned_processes

ROOT = Path(__file__).resolve().parents[2]
ENV = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}


def wait_for(condition):
    deadline = time.monotonic() + 8
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("Synthetic process did not reach the expected state")
        time.sleep(.02)


def test_external_policy_transport_registration_closes_startup_gap(tmp_path):
    owner = OwnedProcesses(tmp_path/'policy-processes.json', context={'run_id':'fixture'})
    read_fd, write_fd = os.pipe()
    process = None
    try:
        stat = os.fstat(read_fd)
        owner.starting({'device':stat.st_dev,'inode':stat.st_ino})
        assert json.loads(owner.path.read_text())['pending_gates']
        process = subprocess.Popen([sys.executable,'-m','local_platform.native.processes',
            '--parent-pid',str(os.getpid()),'--startup-gate-fd',str(read_fd),'--',
            sys.executable,'-c','import time; time.sleep(60)'], env=ENV, cwd=ROOT,
            pass_fds=(read_fd,), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        identity = process_identity(process.pid)
        owner.started(identity)
        stored = json.loads(owner.path.read_text())
        assert stored['processes'] == [identity] and not stored['pending_gates']
        os.write(write_fd,b'1')
    finally:
        os.close(read_fd); os.close(write_fd)
        owner.close()
        if process is not None:
            process.wait(timeout=5)
    assert not _live_group(identity)


def test_slow_durable_registration_can_acknowledge_a_live_child():
    read_fd, write_fd = os.pipe()
    child = """
import os, sys
from local_platform.native.processes import await_startup_gate
print('waiting', flush=True)
await_startup_gate(int(sys.argv[1]), os.getppid())
print('acknowledged', flush=True)
"""
    with subprocess.Popen([sys.executable, '-B', '-c', child, str(read_fd)],
                          env=ENV, cwd=ROOT, pass_fds=(read_fd,), stdout=subprocess.PIPE,
                          text=True) as process:
        os.close(read_fd)
        try:
            assert process.stdout.readline().strip() == 'waiting'
            # Storage sync on the workstation exceeded the old 30-second gate.
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=31)
            os.write(write_fd, b'1')
        finally:
            os.close(write_fd)
        output, _ = process.communicate(timeout=5)
        assert process.returncode == 0 and output.strip() == 'acknowledged'


def test_command_observes_its_durable_identity_before_starting(tmp_path):
    registry, marker = tmp_path / "processes.json", tmp_path / "ready"
    code = """import json,os,sys
from pathlib import Path
value=json.loads(Path(sys.argv[1]).read_text())
assert not value['pending_gates']
assert os.getppid() in [row['pid'] for row in value['processes']]
assert str(os.getppid()) in value['supervised_processes']
Path(sys.argv[2]).write_text('registered')
"""
    with (tmp_path / "log").open("wb") as log, OwnedProcesses(registry) as owner:
        child = owner.start([sys.executable, "-c", code, str(registry), str(marker)], cwd=ROOT, env=ENV, stdout=log)
        assert child.wait(timeout=8) == 0
        assert marker.read_text() == "registered"
    assert owner.closed and not _live_group(owner.registry["processes"][0])


def test_failed_registration_does_not_run_command_or_leak_process(tmp_path, monkeypatch):
    marker = tmp_path / "must-not-run"
    owner = OwnedProcesses(tmp_path / "processes.json")
    persist = owner._persist

    def fail_after_spawn():
        if owner.handles:
            raise OSError("synthetic registry commit failure")
        persist()

    monkeypatch.setattr(owner, "_persist", fail_after_spawn)
    with (tmp_path / "log").open("wb") as log:
        with pytest.raises(OSError, match="registry commit"):
            owner.start([sys.executable, "-c", "from pathlib import Path; Path(__import__('sys').argv[1]).touch()", str(marker)],
                        cwd=ROOT, env=ENV, stdout=log)
    assert not marker.exists() and owner.closed
    assert all(process.poll() is not None for process in owner.handles)


def test_recovery_reaps_grandchild_after_owner_is_killed(tmp_path):
    registry, marker = tmp_path / "processes.json", tmp_path / "ready"
    native = """import subprocess,sys,time
from pathlib import Path
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
"""
    supervisor = """import sys,time
from pathlib import Path
from local_platform.native.processes import OwnedProcesses
owner=OwnedProcesses(sys.argv[1])
with Path(sys.argv[2]).open('wb') as log:
 owner.start([sys.executable,'-c',sys.argv[3],sys.argv[4]],cwd=sys.argv[5],env=dict(__import__('os').environ),stdout=log)
 time.sleep(60)
"""
    process = subprocess.Popen([sys.executable, "-c", supervisor, str(registry), str(tmp_path / "child.log"),
                                native, str(marker), str(ROOT)], cwd=ROOT, env=ENV,
                               start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(marker.exists)
        identity = json.loads(registry.read_text())["processes"][0]
        grandchild = int(marker.read_text())
        assert grandchild not in _live_group(identity)
        os.kill(grandchild, 0)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        assert reap_owned_processes(registry)["reaped"]
        assert not _live_group(identity)
        assert not Path(f'/proc/{grandchild}').exists()
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        if registry.exists():
            reap_owned_processes(registry)


def test_existing_invocation_registry_cannot_be_replaced(tmp_path):
    path = tmp_path / "processes.json"
    with OwnedProcesses(path):
        with pytest.raises(FileExistsError):
            OwnedProcesses(path)


def test_one_failed_reap_still_stops_the_other_owned_processes(tmp_path):
    owner = OwnedProcesses(tmp_path / 'processes.json')
    sleeper = [sys.executable, '-c', 'import time; time.sleep(60)']
    first = owner.start(sleeper, cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL)
    second = owner.start(sleeper, cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL)
    wait_for(lambda: Path(second.supervision['receipt'] + '.worker.json').exists())
    worker = second.worker_pid
    original = first.stop_and_reap

    def fail_once(timeout=10):
        first.stop_and_reap = original
        raise RuntimeError('policy cleanup receipt mismatch')

    first.stop_and_reap = fail_once
    with pytest.raises(RuntimeError, match='policy cleanup receipt mismatch'):
        owner.close()
    assert second.returncode is not None and not Path(f'/proc/{worker}').exists()
    assert first.wait(timeout=10) is not None
