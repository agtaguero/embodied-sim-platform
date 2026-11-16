"""Queue/capacity fault injection; no native simulator or model is loaded."""
import threading
import time
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.execution_capacity import CapacityOwnershipError, ExecutionCapacity
from local_platform.external_policy import ExternalCleanupPending
from local_platform.runs.manager import Manager


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Queue fixture did not reach the expected lifecycle boundary")
        time.sleep(.01)


class SyntheticService:
    def __init__(self, manager):
        self.manager, self.calls, self.blocked = manager, [], False
        self.prepare_error = None

    def get(self, identifier):
        return {"deleted": False}

    def prepare_run(self, run_id):
        self.calls.append(("prepare", run_id))
        assert len(self.manager.execution_fds(run_id)) == 2
        if self.prepare_error:
            raise self.prepare_error

    def execute_environment(self, run_id):
        self.calls.append(("execute", run_id))
        self.manager.store.update(run_id, status="running")
        self.manager.store.update(run_id, status="succeeded")

    def assert_stopped(self, run_id):
        self.calls.append(("cleanup", run_id))
        assert self.manager.compute_lock.claim("evaluation", "must-wait", timeout=0) is None
        if self.blocked:
            raise RuntimeError("Synthetic model group cleanup remains incomplete")
        self.manager.processes.pop(run_id, None)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.execution_capacity.gpu.discover", lambda: [
        {"index": 0, "uuid": "GPU-00000000-0000-0000-0000-000000000001", "name": "test",
         "memory_total_mib": 8192, "memory_free_mib": 8192}])
    value = Manager(tmp_path)
    value.compute_lock.start()
    value.compute_lock.configure(cpu_slots=1)
    value._started = True
    value.robotwin_serial_execution = SyntheticService(value)
    # Neither a generic policy RPC nor a legacy environment may serve RoboTwin.
    monkeypatch.setattr(value, "policy_session", lambda *_: pytest.fail("Legacy policy_session was entered"))
    monkeypatch.setattr(value, "execute_environment", lambda *_: pytest.fail("Legacy environment was entered"))
    monkeypatch.setattr(value, "terminate", lambda process: setattr(process, "terminated", True))
    try:
        yield value
    finally:
        value.robotwin_serial_execution.blocked = False
        value.close()
        value.store.db.close()
        value.models.db.close()


def queued(manager):
    run, _ = manager.store.create({"source_kind": "robotwin_serial_native", "robotwin_serial_execution_id": "synthetic", "purpose": "model_evaluation",
                                  "benchmark_id": "robotwin", "task_id": "synthetic-task"}, {}, None)
    return run["id"]


def test_native_cleanup_retries_inherited_lease_without_holding_control_lock(manager):
    children, errors = [], []
    identifier = queued(manager)

    def execute(run_id):
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"],
                                 stdin=subprocess.PIPE, start_new_session=True,
                                 pass_fds=manager.execution_fds(run_id))
        children.append(child)
        manager.store.update(run_id, status="cancelled")

    manager.robotwin_serial_execution.execute_environment = execute

    def run():
        try:
            manager.execute(identifier)
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_for(lambda: identifier in manager._pending_execution_cleanup)
        wait_for(lambda: manager.compute_lock.snapshot()["active"][0]["state"] == "releasing")
        assert manager.proc_lock.acquire(blocking=False)
        manager.proc_lock.release()
        assert identifier in manager.execution_leases
        children[0].communicate(b"x", timeout=3)
        thread.join(timeout=3)
        assert not thread.is_alive() and not errors
        assert manager.store.get(identifier)["status"] == "cancelled"
        assert not manager.execution_leases and not manager._pending_execution_cleanup
        lease = manager.compute_lock.claim("evaluation", "after-native-cleanup", timeout=0)
        assert lease is not None
        lease.release()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=3)
        thread.join(timeout=3)


def test_bilateral_queue_routes_directly_and_holds_gpu_lease_through_cleanup(manager):
    run_id = queued(manager)
    manager.execute(run_id)
    assert manager.robotwin_serial_execution.calls == [("prepare", run_id), ("execute", run_id), ("cleanup", run_id)]
    assert manager.store.get(run_id)["status"] == "succeeded"
    assert not manager.execution_leases and not manager._pending_execution_cleanup
    assert manager.compute_lock.snapshot()["active"] == []


def test_prepare_failure_before_spawn_releases_lease_after_empty_cleanup(manager):
    run_id = queued(manager)
    manager.robotwin_serial_execution.prepare_error = ValueError("Synthetic changed frozen binding")
    with pytest.raises(ValueError, match="changed frozen"):
        manager.execute(run_id)
    assert manager.robotwin_serial_execution.calls == [("prepare", run_id), ("cleanup", run_id)]
    assert not manager.execution_leases and not manager._pending_execution_cleanup
    assert not manager.processes and not manager.compute_lock.snapshot()["active"]


def test_reap_failure_retains_lease_owner_and_delete_barrier_until_close_retry(manager):
    run_id = queued(manager)
    service = manager.robotwin_serial_execution
    service.blocked = True
    with pytest.raises(RuntimeError, match="cleanup"):
        manager.execute(run_id)
    lease = manager.execution_leases[run_id]
    assert run_id in manager._pending_execution_cleanup
    lease.assert_current()
    with pytest.raises(HTTPException) as blocked_delete:
        manager.delete(run_id)
    assert blocked_delete.value.status_code == 409
    assert manager.compute_lock.claim("run", "next-execution", timeout=0) is None
    with pytest.raises(RuntimeError):
        manager.close()
    assert manager._started and manager.compute_lock.snapshot()["status"] == "draining"
    assert run_id in manager.execution_leases and run_id in manager._pending_execution_cleanup
    replacement = ExecutionCapacity(manager.directory)
    try:
        with pytest.raises(CapacityOwnershipError):
            replacement.start()
    finally:
        replacement.close()
    service.blocked = False
    manager.close()
    assert not manager._started
    assert not manager.execution_leases and not manager._pending_execution_cleanup


def test_cleanup_failure_blocks_next_queued_run_but_waiting_cancel_stays_terminal(manager):
    first = queued(manager)
    service = manager.robotwin_serial_execution
    service.blocked = True
    with pytest.raises(RuntimeError, match="cleanup"):
        manager.execute(first)
    second = queued(manager)
    errors = []

    def execute():
        try:
            manager.execute(second)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=execute)
    thread.start()
    try:
        wait_for(lambda: bool(manager.compute_lock.snapshot()["waiting"]))
        manager.cancel(second)
        thread.join(timeout=3)
        assert not thread.is_alive() and not errors
        assert manager.store.get(second)["status"] == "cancelled"
        assert not any(identifier == second for _, identifier in service.calls)
        assert first in manager.execution_leases and second not in manager.execution_leases
    finally:
        manager.cancel(second)
        thread.join(timeout=3)
        service.blocked = False


def test_active_cancel_is_persisted_before_stop_and_cannot_publish_success(manager, monkeypatch):
    run_id = queued(manager)
    entered, stopped = threading.Event(), threading.Event()
    errors = []

    def execute_native(identifier):
        manager.store.update(identifier, status="running")
        manager.processes[identifier] = SimpleNamespace(terminated=False)
        entered.set()
        assert stopped.wait(timeout=3)
        # A returned result racing cancellation must retain the terminal barrier.
        manager.store.update(identifier, status="succeeded")

    def terminate(process):
        assert manager.store.get(run_id)["status"] == "cancelled"
        process.terminated = True
        stopped.set()

    monkeypatch.setattr(manager.robotwin_serial_execution, "execute_environment", execute_native)
    monkeypatch.setattr(manager, "terminate", terminate)

    def execute():
        try:
            manager.execute(run_id)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=execute)
    thread.start()
    try:
        assert entered.wait(timeout=3)
        result = manager.cancel(run_id)
        thread.join(timeout=3)
        assert result["status"] == manager.store.get(run_id)["status"] == "cancelled"
        assert not thread.is_alive() and not errors
        assert not manager.execution_leases and not manager._pending_execution_cleanup
        assert not manager.processes and not manager.compute_lock.snapshot()["active"]
    finally:
        stopped.set()
        thread.join(timeout=3)


def test_external_cleanup_retains_its_lease_without_entering_robotwin_cleanup(manager, monkeypatch):
    """The combined manager keeps each backend's shutdown ownership separate."""
    held = []
    confirmed = False

    def hold(lease, session_ids):
        held.append((lease, session_ids))

    def finish():
        if not confirmed:
            raise RuntimeError("synthetic external close is unconfirmed")
        for lease, _ in held:
            lease.release("failed")
        held.clear()

    @contextmanager
    def external_session(run_id):
        yield {"external_fixture": True}
        raise ExternalCleanupPending(["synthetic-external-session"])

    manager.models.cleanup = SimpleNamespace(hold=hold)
    manager.models.finish_external_cleanup = finish
    monkeypatch.setattr(manager, "policy_session", external_session)
    monkeypatch.setattr(manager, "execute_environment", lambda identifier, config:
                        manager.store.update(identifier, status="succeeded"))
    run, _ = manager.store.create({"source_kind": "official_tasks", "purpose": "model_evaluation",
                                  "benchmark_id": "libero", "task_id": "synthetic-task"}, {}, None)
    try:
        with pytest.raises(ExternalCleanupPending):
            manager.execute(run["id"])
        assert len(held) == 1 and held[0][1] == ("synthetic-external-session",)
        held[0][0].assert_current()
        assert not manager.execution_leases and not manager._pending_execution_cleanup
        assert manager.robotwin_serial_execution.calls == []
        assert manager.compute_lock.claim("run", "blocked-until-external-close", timeout=0) is None
        with pytest.raises(RuntimeError, match="external close is unconfirmed"):
            manager.close()
        assert manager._started and manager.compute_lock.snapshot()["status"] == "draining"
        assert manager.compute_lock.snapshot()["active_count"] == 1
    finally:
        confirmed = True
        manager.close()
    assert not held and not manager._started
    assert manager.robotwin_serial_execution.calls == []


def test_retired_native_queue_item_cannot_launch_old_evaluator(manager):
    old = SyntheticService(manager)
    manager.robotwin_execution = old
    run, _ = manager.store.create({"source_kind": "robotwin_native", "purpose": "model_evaluation",
                                  "benchmark_id": "robotwin", "task_id": "historical"}, {}, None)
    with pytest.raises(RuntimeError, match="已退役"):
        manager.execute(run["id"])
    assert old.calls == [("cleanup", run["id"])]
    assert not manager.execution_leases
