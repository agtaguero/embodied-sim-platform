"""Driver queries never hold the capacity lock or an open write transaction."""
import sqlite3
import threading

from local_platform.execution_capacity import ExecutionCapacity, gpu

DEVICE = {'index': 0, 'uuid': 'GPU-a', 'name': 'test', 'memory_total_mib': 24000, 'memory_free_mib': 24000}


def _lock_is_free(capacity):
    result = []

    def probe():
        acquired = capacity._condition.acquire(timeout=2)
        if acquired:
            capacity._condition.release()
        result.append(acquired)
    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return result[0]


def _database_accepts_a_writer(capacity):
    with sqlite3.connect(capacity.database_path, timeout=0) as db:
        try:
            db.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError:
            return False
        db.execute('ROLLBACK')
        return True


def test_every_driver_query_runs_outside_the_lock_and_transaction(tmp_path, monkeypatch):
    capacity = ExecutionCapacity(tmp_path).start()
    observations = []

    def discover():
        observations.append((_lock_is_free(capacity), _database_accepts_a_writer(capacity)))
        return [dict(DEVICE)]
    monkeypatch.setattr(gpu, 'discover', discover)
    try:
        operations = [capacity.snapshot,
                      lambda: capacity.claim('test', 'gpu-run', mode='gpu', timeout=1).release(),
                      lambda: capacity.configure(gpu_devices=[0]),
                      lambda: capacity.configure(gpu_devices='auto'),
                      capacity.begin_shutdown]
        for operation in operations:
            capacity._gpu_checked_at = 0.0  # Force a fresh query for each entry point.
            operation()
        assert len(observations) >= len(operations)
        assert set(observations) == {(True, True)}
    finally:
        capacity.close()


def test_a_hung_driver_query_does_not_stall_cpu_work_or_other_snapshots(tmp_path, monkeypatch):
    capacity = ExecutionCapacity(tmp_path).start()
    monkeypatch.setattr(gpu, 'discover', lambda: [dict(DEVICE)])
    capacity.snapshot()  # An existing device snapshot is reused while a query hangs.
    entered, release = threading.Event(), threading.Event()

    def hung():
        entered.set()
        release.wait(10)
        return [dict(DEVICE)]
    monkeypatch.setattr(gpu, 'discover', hung)
    capacity._gpu_checked_at = 1.0  # Stale, but present: the next caller refreshes.
    refresher = threading.Thread(target=capacity.snapshot)
    refresher.start()
    try:
        assert entered.wait(5)
        lease = capacity.claim('test', 'cpu-run', mode='cpu_shared', timeout=1)
        assert lease is not None
        lease.release()
        assert [row['uuid'] for row in capacity.snapshot()['gpu_devices']] == ['GPU-a']
    finally:
        release.set()
        refresher.join(10)
        capacity.close()
