"""Real threads and persistent fences for the finite local execution budget."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
import threading
import time

import pytest

from local_platform.execution_capacity import (
    CapacityConflict, CapacityOwnershipError, ExecutionCapacity, LeaseLostError,
)


def until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("Timed out waiting for capacity test condition")
        time.sleep(.005)


@pytest.fixture
def capacity(tmp_path):
    value = ExecutionCapacity(tmp_path).start()
    try:
        yield value
    finally:
        value.close()


def test_constructor_does_not_claim_or_initialize_data_and_unavailable_is_explicit(tmp_path):
    directory = tmp_path / "not-started"
    capacity = ExecutionCapacity(directory)
    assert not directory.exists()
    snapshot = capacity.snapshot()
    assert snapshot["status"] == "unavailable" and snapshot["cpu_slots"] is None
    assert snapshot["multi_node"] is False and snapshot["gpu_parallelism"] is False
    assert str(tmp_path) not in json.dumps(snapshot)
    with pytest.raises(CapacityOwnershipError):
        capacity.claim("generation", "unstarted", timeout=0)
    with pytest.raises(CapacityOwnershipError):
        capacity.configure(2)
    capacity.close()


def test_configuration_is_persistent_versioned_and_bounded(capacity):
    initial = capacity.snapshot()
    assert initial["cpu_slots"] == 1 and initial["configuration_version"] == 1
    assert initial["owner_id"] == initial["owner"]["owner"]
    changed = capacity.configure(2)
    assert changed["cpu_slots"] == 2 and changed["configuration_version"] == 2
    assert capacity.configure(2)["configuration_version"] == 2
    for invalid in (0, -1, True, 2.0, "2", 2**63):
        with pytest.raises(ValueError):
            capacity.configure(invalid)
    capacity.close()
    reopened = ExecutionCapacity(capacity.directory).start()
    try:
        assert reopened.snapshot()["cpu_slots"] == 2
        assert reopened.snapshot()["owner_id"] != initial["owner_id"]
    finally:
        reopened.close()


def test_two_shared_slots_overlap_and_third_waits(capacity):
    capacity.configure(2)
    first = capacity.claim("generation", "one", "cpu_shared", timeout=0)
    with ThreadPoolExecutor(max_workers=2) as pool:
        second = pool.submit(capacity.claim, "generation", "two", "cpu_shared").result(2)
        third = pool.submit(capacity.claim, "generation", "three", "cpu_shared")
        until(lambda: capacity.snapshot()["waiting_count"] == 1)
        assert capacity.snapshot()["active_count"] == 2 and not third.done()
        assert len({first.id, second.id}) == 2
        first.release()
        replacement = third.result(2)
        assert replacement.fencing_token > second.fencing_token
        assert capacity.snapshot()["active_count"] == 2
        second.release()
        replacement.release()
    assert not capacity.locked()


def test_fifo_exclusive_waiter_cannot_be_overtaken_by_shared_work(capacity):
    capacity.configure(2)
    active = capacity.claim("generation", "active", "cpu_shared")
    with ThreadPoolExecutor(max_workers=2) as pool:
        exclusive = pool.submit(capacity.claim, "evaluation", "exclusive", "exclusive")
        until(lambda: capacity.snapshot()["waiting_count"] == 1)
        shared = pool.submit(capacity.claim, "generation", "later", "cpu_shared")
        until(lambda: capacity.snapshot()["waiting_count"] == 2)
        assert [row["run_id"] for row in capacity.snapshot()["waiting"]] == ["exclusive", "later"]
        assert capacity.snapshot()["active_count"] == 1
        active.release()
        exclusive_lease = exclusive.result(2)
        assert not shared.done()
        assert capacity.snapshot()["active"][0]["mode"] == "exclusive"
        exclusive_lease.release()
        shared.result(2).release()


def test_wait_cancellation_timeout_and_busy_configuration(capacity):
    active = capacity.claim("generation", "active")
    assert capacity.claim("generation", "timeout", timeout=.01) is None
    assert not capacity.snapshot()["waiting"]
    cancel = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(capacity.claim, "generation", "cancel", cancel=cancel)
        until(lambda: capacity.snapshot()["waiting_count"] == 1)
        with pytest.raises(CapacityConflict):
            capacity.configure(2)
        # Hold the condition across release to exercise the actual waiter-only
        # configuration barrier before the waiting thread can claim a slot.
        with capacity._condition:
            active.release()
            assert not capacity.snapshot()["active"]
            with pytest.raises(CapacityConflict):
                capacity.configure(2)
            cancel.set()
        assert waiting.result(2) is None
    assert not capacity.snapshot()["waiting"]
    assert capacity.configure(2)["cpu_slots"] == 2


def test_cancel_callback_never_holds_capacity_lock(capacity):
    active = capacity.claim("generation", "active")
    application_lock = threading.Lock()
    callback_entered = threading.Event()

    def cancel():
        callback_entered.set()
        with application_lock:
            return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        with application_lock:
            waiting = pool.submit(capacity.claim, "training", "queued", cancel=cancel)
            assert callback_entered.wait(2)
            # Publication holds the application lock, then fences its lease.
            active.assert_current()
        assert waiting.result(2) is None
    active.release()


@pytest.mark.parametrize("callback_form", [True, False])
def test_cancellation_between_precheck_and_grant_never_hands_out_lease(capacity, callback_form):
    active = capacity.claim("generation", "active-before-cancel")
    cancelled = threading.Event()
    sampled_before_grant = threading.Event()
    finish_precheck = threading.Event()
    calls = 0

    def cancellation_check():
        nonlocal calls
        assert not capacity._condition._is_owned()
        calls += 1
        value = cancelled.is_set()
        if calls == 2:
            # Preserve a False sample before the claimant takes the capacity
            # lock, then make cancellation happen before it can grant a lease.
            sampled_before_grant.set()
            assert finish_precheck.wait(2)
        return value

    class CancellationSignal:
        is_set = staticmethod(cancellation_check)

    signal = cancellation_check if callback_form else CancellationSignal()
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(capacity.claim, "generation", "cancel-at-grant", cancel=signal)
        try:
            assert sampled_before_grant.wait(2)
            with capacity._condition:
                active.release()
                cancelled.set()
                finish_precheck.set()
            assert waiting.result(2) is None
        finally:
            finish_precheck.set()
    assert calls == 3
    assert not capacity.snapshot()["active"] and not capacity.snapshot()["waiting"]
    with sqlite3.connect(capacity.database_path) as db:
        assert db.execute("SELECT state FROM capacity_leases WHERE run_id='cancel-at-grant'").fetchone()[0] == "cancelled"
    assert not list(capacity._lease_directory.glob("*.lock"))


def test_cancellation_callback_failure_reclaims_provisional_grant(capacity):
    calls = 0

    def cancellation_check():
        nonlocal calls
        assert not capacity._condition._is_owned()
        calls += 1
        if calls == 3:
            raise RuntimeError("Cancellation callback failed after grant")
        return False

    with pytest.raises(RuntimeError, match="callback failed after grant"):
        capacity.claim("generation", "callback-error", cancel=cancellation_check)
    assert calls == 3
    assert not capacity.snapshot()["active"] and not capacity.snapshot()["waiting"]
    assert not list(capacity._lease_directory.glob("*.lock"))
    with sqlite3.connect(capacity.database_path) as db:
        assert db.execute("SELECT state FROM capacity_leases WHERE run_id='callback-error'").fetchone()[0] == "failed"


def test_callback_failure_with_failed_reclamation_keeps_provisional_capacity(capacity, monkeypatch):
    calls = 0
    provisional = []
    original_release = capacity._release

    def cancellation_check():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("Cancellation callback failed after grant")
        return False

    def failed_release(lease, outcome):
        provisional.append(lease)
        assert outcome == "failed"
        raise CapacityConflict("Injected reclamation failure")

    monkeypatch.setattr(capacity, "_release", failed_release)
    try:
        with pytest.raises(CapacityConflict, match="reclamation failure") as failure:
            capacity.claim("generation", "callback-reclamation-error", cancel=cancellation_check)
        assert isinstance(failure.value.__context__, RuntimeError)
        assert capacity.snapshot()["active"][0]["id"] == provisional[0].id
        capacity.assert_owner()
        assert capacity.claim("generation", "must-remain-blocked", timeout=0) is None
    finally:
        monkeypatch.setattr(capacity, "_release", original_release)
        for lease in provisional:
            lease.release("failed")


def test_compatibility_lock_uses_run_scope_and_refuses_cross_thread_release(capacity):
    with capacity.scope("model_validation", "model-42"):
        assert capacity.acquire(timeout=.1)
        lease = capacity.current_lease
        assert (lease.scope, lease.run_id, lease.mode) == ("model_validation", "model-42", "exclusive")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(RuntimeError, match="This thread"):
                pool.submit(capacity.release).result(2)
        lease.assert_current()
        capacity.release()
    with capacity:
        assert capacity.current_lease.scope == "legacy"
        with pytest.raises(RuntimeError, match="reentrant"):
            capacity.acquire(False)
    assert capacity.current_lease is None


def test_duplicate_run_and_old_or_forged_tokens_cannot_release_new_attempt(capacity):
    old = capacity.claim("generation", "same")
    with pytest.raises(CapacityConflict):
        capacity.claim("generation", "same", timeout=0)
    forged = replace(old, fencing_token=old.fencing_token + 1)
    with pytest.raises(LeaseLostError):
        forged.assert_current()
    with pytest.raises(LeaseLostError):
        forged.release()
    assert old.release("failed")
    current = capacity.claim("generation", "same")
    assert current.fencing_token > old.fencing_token
    assert old.release() is False
    with pytest.raises(LeaseLostError):
        old.assert_current()
    current.assert_current()
    current.release()


def test_second_owner_is_refused_without_mutating_live_owner(capacity):
    lease = capacity.claim("generation", "live")
    second = ExecutionCapacity(capacity.directory, cpu_slots=2)
    try:
        with pytest.raises(CapacityOwnershipError, match="still owns"):
            second.start()
        assert capacity.snapshot()["cpu_slots"] == 1
        lease.assert_current()
    finally:
        second.close()
    lease.release()


def test_close_wakes_waiters_and_revokes_old_tokens(capacity):
    active = capacity.claim("generation", "active")
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(capacity.claim, "training", "waiting")
        until(lambda: capacity.snapshot()["waiting_count"] == 1)
        capacity.close()
        assert waiting.result(2) is None
    with pytest.raises(CapacityOwnershipError):
        active.assert_current()
    with pytest.raises(CapacityOwnershipError):
        active.release()
    reopened = ExecutionCapacity(capacity.directory).start()
    try:
        current = reopened.claim("generation", "active")
        assert current.fencing_token > active.fencing_token
        assert not reopened.snapshot()["waiting"]
        current.release()
        with sqlite3.connect(capacity.database_path) as db:
            assert db.execute("SELECT state FROM capacity_leases WHERE id=?", (active.id,)).fetchone()[0] == "interrupted"
    finally:
        reopened.close()


def test_begin_shutdown_wakes_waiters_and_preserves_owner_and_active_lease(capacity):
    active = capacity.claim("generation", "publishing")
    descriptors = active.pass_fds
    owner = capacity.snapshot()["owner_id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(capacity.claim, "generation", "waiting")
        until(lambda: capacity.snapshot()["waiting_count"] == 1)
        stopped = capacity.begin_shutdown()
        assert waiting.result(2) is None
    assert stopped["status"] == "draining" and stopped["accepting"] is False
    assert stopped["owner_id"] == owner and stopped["waiting"] == []
    assert stopped["active"][0]["id"] == active.id
    active.assert_current()
    capacity.assert_owner()
    assert active.pass_fds == descriptors
    assert capacity.claim("generation", "late", timeout=0) is None
    assert capacity.acquire(blocking=False) is False
    with pytest.raises(CapacityConflict, match="no longer accepting"):
        with capacity:
            pytest.fail("Shutdown must not enter an unleased lock context")
    replacement = ExecutionCapacity(capacity.directory)
    try:
        with pytest.raises(CapacityOwnershipError):
            replacement.start()
    finally:
        replacement.close()
    assert active.release()
    assert capacity.snapshot()["active"] == []
    with pytest.raises(CapacityConflict, match="shutting down"):
        capacity.configure(2)
    assert capacity.start() is capacity
    assert capacity.stop_accepting()["status"] == "draining"
    assert capacity.claim("generation", "still-stopped", timeout=0) is None


def test_lost_durable_owner_cannot_publish_or_release(capacity):
    active = capacity.claim("generation", "active")
    with sqlite3.connect(capacity.database_path) as db:
        db.execute("UPDATE capacity_owners SET state='interrupted' WHERE owner=?", (active.owner,))
    with pytest.raises(CapacityOwnershipError):
        active.assert_current()
    with pytest.raises(CapacityOwnershipError):
        active.release()
    assert capacity.snapshot()["status"] == "unavailable"
    capacity.close()


@pytest.mark.parametrize("scope,run_id,mode", [("", "run", "exclusive"), ("../scope", "run", "exclusive"),
    ("generation", "../run", "exclusive"), ("generation", "run", "gpu_shared"), ("generation", "run", [])])
def test_invalid_run_scope_or_mode_is_rejected(capacity, scope, run_id, mode):
    with pytest.raises(ValueError):
        capacity.claim(scope, run_id, mode, timeout=0)
    assert not capacity.snapshot()["active"] and not capacity.snapshot()["waiting"]
