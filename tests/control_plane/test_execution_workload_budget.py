"""Native execution and service work have separate per-task CPU budgets."""
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.execution_capacity import ExecutionCapacity, service
from local_platform.execution_capacity.api import mount_execution_capacity_api
from local_platform.execution_capacity.configuration import dispatch_workers


@pytest.fixture
def capacity(tmp_path):
    value = ExecutionCapacity(tmp_path).start()
    yield value
    value.close()


def test_native_execution_defaults_to_four_threads_and_services_to_one(capacity):
    snapshot = capacity.snapshot()
    assert (snapshot['execution_cpu_slots'], snapshot['configured_execution_cpu_slots'], snapshot['task_cpu_slots']) == (4, None, 1)
    with capacity.claim('test', 'native', mode='cpu_shared', workload='execution') as lease:
        environment = lease.child_environment({})
        assert lease.cpu_slots == 4
        assert environment['OMP_NUM_THREADS'] == environment['LP_NUM_THREADS'] == environment['SIM_PLATFORM_CPU_SLOTS'] == '4'
    with capacity.claim('test', 'service', mode='cpu_shared') as lease:
        assert lease.cpu_slots == 1 and lease.child_environment({})['OMP_NUM_THREADS'] == '1'
    with capacity.claim('test', 'explicit', mode='cpu_shared', workload='execution', cpu_slots=2) as lease:
        assert lease.cpu_slots == 2
    with pytest.raises(ValueError, match='workload'):
        capacity.claim('test', 'unknown', mode='cpu_shared', workload='batch')


def test_automatic_execution_budget_never_exceeds_a_small_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(service, 'available_slots', lambda: 2)
    small = ExecutionCapacity(tmp_path).start()
    try:
        assert small.snapshot()['execution_cpu_slots'] == 2
        with small.claim('test', 'native', mode='cpu_shared', workload='execution') as lease:
            assert lease.cpu_slots == 2
    finally:
        small.close()


def test_execution_budget_is_configurable_versioned_and_bounded(capacity):
    version = capacity.snapshot()['configuration_version']
    configured = capacity.configure(execution_cpu_slots=3)
    assert (configured['execution_cpu_slots'], configured['configured_execution_cpu_slots']) == (3, 3)
    assert configured['configuration_version'] == version + 1
    assert capacity.configure(execution_cpu_slots=3)['configuration_version'] == version + 1
    with pytest.raises(ValueError, match='exceed'):
        capacity.configure(execution_cpu_slots=9)
    automatic = capacity.configure(execution_cpu_slots='auto')
    assert (automatic['execution_cpu_slots'], automatic['configured_execution_cpu_slots']) == (4, None)
    with pytest.raises(sqlite3.IntegrityError):
        capacity._db.execute('UPDATE capacity_resource_config SET execution_cpu_slots=0')


def test_existing_resource_configuration_gains_an_automatic_execution_budget(tmp_path):
    first = ExecutionCapacity(tmp_path).start()
    first.configure(task_cpu_slots=2)
    first.close()
    with sqlite3.connect(tmp_path / 'execution-capacity.sqlite3') as db:
        # Recreate the previous table shape, keeping its row.
        db.executescript('''
            CREATE TABLE previous AS SELECT singleton, cpu_policy, gpu_policy, task_cpu_slots FROM capacity_resource_config;
            DROP TABLE capacity_resource_config;
            ALTER TABLE previous RENAME TO capacity_resource_config;''')
    reopened = ExecutionCapacity(tmp_path).start()
    try:
        snapshot = reopened.snapshot()
        assert (snapshot['task_cpu_slots'], snapshot['configured_execution_cpu_slots'], snapshot['execution_cpu_slots']) == (2, None, 4)
    finally:
        reopened.close()


def test_execution_dispatchers_size_by_the_execution_budget(capacity):
    snapshot = capacity.snapshot()
    assert dispatch_workers(snapshot) == 8
    assert dispatch_workers(snapshot, 'execution') == 2


def test_api_accepts_auto_or_positive_integer_execution_budgets(capacity):
    app = FastAPI()
    mount_execution_capacity_api(app, capacity)
    client = TestClient(app)
    assert client.put('/api/execution-capacity/config', json={'execution_cpu_slots': 2}).json()['execution_cpu_slots'] == 2
    assert client.put('/api/execution-capacity/config', json={'execution_cpu_slots': 'auto'}).json()['execution_cpu_slots'] == 4
    for invalid in (0, -1, '2', True, 1.5, 9):
        assert client.put('/api/execution-capacity/config', json={'execution_cpu_slots': invalid}).status_code == 422, invalid
