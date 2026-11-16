"""Real inherited descriptors remain authoritative after supervisor death."""
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from local_platform.execution_capacity import CapacityConflict, CapacityOwnershipError, ExecutionCapacity, LeaseLostError

ROOT = Path(__file__).resolve().parents[2]


def test_inherited_owner_fd_blocks_recovery_after_early_close(tmp_path):
    capacity = ExecutionCapacity(tmp_path).start()
    lease = capacity.claim("generation", "inherited")
    assert len(lease.pass_fds) == 2 and set(capacity.owner_pass_fds) < set(lease.pass_fds)
    child = subprocess.Popen([sys.executable, "-c", "import sys;print('ready',flush=True);sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, pass_fds=lease.pass_fds,
        start_new_session=True)
    replacement = ExecutionCapacity(tmp_path)
    try:
        assert child.stdout.readline().strip() == "ready"
        capacity.close()
        with pytest.raises(CapacityOwnershipError, match="inherited worker"):
            replacement.start()
        child.communicate(timeout=5)
        replacement.start()
        current = replacement.claim("generation", "replacement")
        assert current.fencing_token > lease.fencing_token
        current.release()
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
        capacity.close()
        replacement.close()


def test_release_retains_capacity_until_inherited_lease_descriptor_is_closed(tmp_path):
    capacity = ExecutionCapacity(tmp_path).start()
    lease = capacity.claim("evaluation", "still-running")
    child = subprocess.Popen([sys.executable, "-c", "import sys;print('ready',flush=True);sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, pass_fds=lease.pass_fds,
        start_new_session=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        with pytest.raises(CapacityConflict, match="still holds"):
            lease.release()
        assert capacity.snapshot()["active"][0]["state"] == "releasing"
        with pytest.raises(LeaseLostError):
            lease.assert_current()
        assert capacity.claim("generation", "must-wait", "cpu_shared", timeout=0) is None
        with pytest.raises(CapacityConflict):
            capacity.configure(2)
        with pytest.raises(CapacityConflict):
            capacity.claim("evaluation", "still-running", timeout=0)
        child.communicate(timeout=5)
        assert lease.release("failed")
        next_lease = capacity.claim("generation", "now-allowed", timeout=0)
        assert next_lease is not None
        next_lease.release()
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
        capacity.close()


def test_individual_lease_gate_also_blocks_recovery_without_owner_descriptor(tmp_path):
    capacity = ExecutionCapacity(tmp_path).start()
    lease = capacity.claim("evaluation", "lease-only-inheritance")
    lease_fd = next(fd for fd in lease.pass_fds if fd not in capacity.owner_pass_fds)
    child = subprocess.Popen([sys.executable, "-c", "import sys;print('ready',flush=True);sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, pass_fds=(lease_fd,),
        start_new_session=True)
    replacement = ExecutionCapacity(tmp_path)
    try:
        assert child.stdout.readline().strip() == "ready"
        capacity.close()
        with pytest.raises(CapacityOwnershipError, match="previous execution lease"):
            replacement.start()
        child.communicate(timeout=5)
        replacement.start()
        assert replacement.snapshot()["active_count"] == 0
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
        capacity.close()
        replacement.close()


def test_abrupt_owner_exit_cannot_recover_while_its_worker_survives(tmp_path):
    record = tmp_path / "worker.json"
    code = """
import json,os,subprocess,sys
from pathlib import Path
from local_platform.execution_capacity import ExecutionCapacity
capacity = ExecutionCapacity(sys.argv[1]).start()
lease = capacity.claim('generation', 'crashed-owner')
child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'],
    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
    start_new_session=True,pass_fds=lease.pass_fds)
Path(sys.argv[2]).write_text(json.dumps({'pid':child.pid,'lease_id':lease.id,'fencing_token':lease.fencing_token}))
os._exit(0)
"""
    parent = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(record)],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    output, error = parent.communicate(timeout=10)
    assert parent.returncode == 0, output + error
    info = json.loads(record.read_text())
    replacement = ExecutionCapacity(tmp_path)
    try:
        with pytest.raises(CapacityOwnershipError):
            replacement.start()
        with sqlite3.connect(replacement.database_path) as db:
            assert db.execute("SELECT state FROM capacity_leases WHERE id=?", (info["lease_id"],)).fetchone()[0] == "active"
        os.killpg(info["pid"], signal.SIGTERM)
        deadline = time.monotonic() + 5
        while True:
            try:
                replacement.start()
                break
            except CapacityOwnershipError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.01)
        with sqlite3.connect(replacement.database_path) as db:
            assert db.execute("SELECT state FROM capacity_leases WHERE id=?", (info["lease_id"],)).fetchone()[0] == "interrupted"
        lease = replacement.claim("generation", "after-crash")
        assert lease.fencing_token > info["fencing_token"]
        lease.release()
    finally:
        try:
            os.killpg(info["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        replacement.close()


@pytest.mark.parametrize('tracked',[False,True])
def test_generic_manager_cleanup_retries_after_child_reclamation(tmp_path,monkeypatch,tracked):
    from contextlib import contextmanager
    from local_platform.runs.manager import Manager
    manager=Manager(tmp_path)
    monkeypatch.setattr('local_platform.native.resource_requirements.run_mode',lambda _: 'cpu_shared')
    manager.start()
    run,_=manager.store.create({'benchmark_id':'cleanup-fixture'}, {}, None)
    run_id=run['id']
    children=[]
    @contextmanager
    def policy(_):
        yield None
    def execute(identifier,_):
        child=subprocess.Popen([sys.executable,'-u','-c',"import sys;print('ready',flush=True);sys.stdin.read()"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,start_new_session=True,
            pass_fds=manager.execution_fds(identifier))
        children.append(child)
        assert child.stdout.readline().strip()=='ready'
        if tracked:
            with manager.proc_lock:
                manager.processes[identifier]=child
    monkeypatch.setattr(manager,'policy_session',policy)
    monkeypatch.setattr(manager,'execute_environment',execute)
    try:
        with pytest.raises((CapacityConflict,RuntimeError)):
            manager.execute(run_id)
        assert run_id in manager.execution_leases and run_id in manager._pending_execution_cleanup
        terminate=manager.terminate
        if tracked:
            def fail_reap(_):
                raise RuntimeError('controlled reap failure')
            monkeypatch.setattr(manager,'terminate',fail_reap)
        with pytest.raises((CapacityConflict,RuntimeError)):
            manager.close()
        assert manager.compute_lock.snapshot()['status']=='draining'
        assert run_id in manager.execution_leases
        if tracked:
            monkeypatch.setattr(manager,'terminate',terminate)
        else:
            children[0].communicate(timeout=5)
        manager.close()
        assert not manager.execution_leases and not manager._pending_execution_cleanup
        assert not manager.processes and manager.compute_lock.snapshot()['status']=='unavailable'
    finally:
        for child in children:
            if child.poll() is None:
                Manager.terminate(child)
            child.communicate(timeout=5)
        monkeypatch.setattr(manager,'terminate',Manager.terminate)
        manager.close()
        manager.models.db.close()
        manager.store.db.close()
