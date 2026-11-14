import os
import sqlite3
import subprocess
import sys

import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.execution_capacity.service import CapacityConflict, InheritedLeaseBusy
from local_platform.execution_capacity import gpu


@pytest.fixture
def capacity(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, 'discover', lambda: [
        {'index': n, 'uuid': 'GPU-' + str(n), 'name': 'test GPU',
         'memory_total_mib': 24000, 'memory_free_mib': 22000} for n in range(2)])
    value = ExecutionCapacity(tmp_path).start()
    value.configure(1, [0, 1])
    yield value
    value.close()


def test_two_cards_are_distinct_and_third_waits(capacity):
    first = capacity.claim('test', 'one', mode='gpu', timeout=0)
    second = capacity.claim('test', 'two', mode='gpu', timeout=0)
    assert {first.gpu_uuid, second.gpu_uuid} == {'GPU-0', 'GPU-1'}
    assert capacity.claim('test', 'three', mode='gpu', timeout=0) is None
    assert capacity.claim('test', 'exclusive', timeout=0) is None
    before = os.environ.get('CUDA_VISIBLE_DEVICES')
    assert first.child_environment({})['CUDA_VISIBLE_DEVICES'] == first.gpu_uuid
    assert second.child_environment({})['CUDA_VISIBLE_DEVICES'] == second.gpu_uuid
    assert os.environ.get('CUDA_VISIBLE_DEVICES') == before
    with pytest.raises(CapacityConflict):
        capacity.configure(1, [])
    first.release()
    third = capacity.claim('test', 'three', mode='gpu', timeout=0)
    assert third.gpu_uuid == first.gpu_uuid
    second.release(); third.release()
    with capacity.claim('test', 'exclusive'):
        assert capacity.claim('test', 'blocked', mode='gpu', timeout=0) is None


def test_gpu_configuration_survives_restart(capacity):
    directory = capacity.directory
    capacity.close()
    other = ExecutionCapacity(directory).start()
    try:
        assert other.snapshot()['gpu_parallelism']
        with other.claim('test', 'new', mode='gpu') as lease:
            assert lease.gpu_uuid == 'GPU-0'
    finally:
        other.close()


def test_inherited_worker_keeps_gpu_reserved(capacity):
    first = capacity.claim('test', 'child', mode='gpu')
    second = capacity.claim('test', 'second', mode='gpu')
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], pass_fds=first.pass_fds)
    try:
        with pytest.raises(InheritedLeaseBusy):
            first.release()
        assert capacity.claim('test', 'blocked', mode='gpu', timeout=0) is None
    finally:
        process.terminate(); process.wait(timeout=10)
        first.release(); second.release()
    assert capacity.snapshot()['active_count'] == 0


def test_unavailable_or_low_memory_device_is_not_granted(capacity, monkeypatch):
    monkeypatch.setattr(gpu, 'discover', lambda: [{'index': 0, 'uuid': 'GPU-0', 'memory_free_mib': 1}])
    assert capacity.claim('test', 'blocked', mode='gpu', timeout=0) is None
    assert capacity.snapshot()['waiting_count'] == 0


def test_gpu_off_preserves_exclusive_serial_semantics(capacity):
    capacity.configure(1, [])
    with capacity.claim('test', 'one', mode='gpu') as lease:
        assert lease.mode == 'exclusive' and lease.gpu_uuid is None
        assert capacity.claim('test', 'two', mode='gpu', timeout=0) is None


def test_legacy_database_migration_preserves_fencing_and_history(tmp_path, monkeypatch):
    # Persist the actual v1 table constraints, then open with the new allocator.
    with sqlite3.connect(tmp_path / 'execution-capacity.sqlite3') as db:
        db.executescript("""
        CREATE TABLE capacity_owners(owner TEXT PRIMARY KEY,pid INTEGER NOT NULL,created_at TEXT NOT NULL,finished_at TEXT,state TEXT NOT NULL);
        INSERT INTO capacity_owners VALUES('old',1,'before','done','closed');
        CREATE TABLE capacity_leases(fencing_token INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT NOT NULL UNIQUE,owner TEXT NOT NULL REFERENCES capacity_owners(owner),scope TEXT NOT NULL,run_id TEXT NOT NULL,mode TEXT NOT NULL CHECK(mode IN ('exclusive','cpu_shared')),state TEXT NOT NULL,created_at TEXT NOT NULL,finished_at TEXT);
        INSERT INTO capacity_leases VALUES(42,'old-id','old','test','history','exclusive','completed','before','done');
        CREATE TABLE capacity_waiters(position INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT NOT NULL UNIQUE,owner TEXT NOT NULL REFERENCES capacity_owners(owner),scope TEXT NOT NULL,run_id TEXT NOT NULL,mode TEXT NOT NULL CHECK(mode IN ('exclusive','cpu_shared')),created_at TEXT NOT NULL,UNIQUE(scope,run_id));
        """)
    value = ExecutionCapacity(tmp_path).start()
    try:
        with value.claim('test', 'next') as lease:
            assert lease.fencing_token == 43
        row = value._db.execute("SELECT * FROM capacity_leases WHERE id='old-id'").fetchone()
        assert row['state'] == 'completed' and row['gpu_uuid'] is None
    finally:
        value.close()


def test_only_verified_entrypoints_use_device_leases():
    assert gpu.run_supports_gpu_lease({'source_kind': 'maniskill_native'})
    assert gpu.run_supports_gpu_lease({'benchmark_id': 'maniskill'})
    assert not gpu.run_supports_gpu_lease({'benchmark_id': 'maniskill', 'purpose': 'model_evaluation'})
    assert not gpu.run_supports_gpu_lease({'source_kind': 'robodojo_native'})
    assert gpu.generation_supports_gpu_lease({'recipe': {'provider': 'maniskill_official_ppo'}})
    assert not gpu.generation_supports_gpu_lease({'recipe': {'provider': 'robocasa_mimicgen'}})
