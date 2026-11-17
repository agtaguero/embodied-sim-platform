"""Atomic resource requests, trusted minima, migration and full lease lifetimes."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import subprocess
import sys
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.execution_capacity import (CapacityUnavailable, ExecutionCapacity, InheritedLeaseBusy,
                                               LeaseLostError, ResourceRequest, Resources)
from local_platform.execution_capacity import gpu, service
from local_platform.execution_capacity.api import mount_execution_capacity_api
from local_platform.execution_capacity.memory import Capacity
from local_platform.execution_capacity.profiles import load_profile
from local_platform.execution_capacity.resources import digest


@pytest.fixture
def pool(tmp_path, monkeypatch):
    availability = {'ram': 8000, 'storage': 16000}
    monkeypatch.setattr(service, 'memory_capacity', lambda: Capacity(8000, availability['ram']))
    monkeypatch.setattr(service, 'storage_capacity', lambda _: Capacity(16000, availability['storage']))
    monkeypatch.setattr(gpu, 'discover', lambda: [{'index': 0, 'uuid': 'GPU-a', 'name': 'test',
                                               'memory_total_mib': 24000, 'memory_free_mib': 22000}])
    capacity = ExecutionCapacity(tmp_path).start()
    try:
        yield capacity, availability
    finally:
        capacity.close()


def request(*, cpu=1, ram=1000, vram=0, storage=1000, policy='minimum'):
    resources = Resources(cpu, ram, vram, storage)
    return ResourceRequest(resources, 'tested-profile.v1', digest(resources.to_dict()), policy)


def test_auto_request_tracks_cpu_share_and_whole_gpu_reservation(pool):
    capacity, _ = pool
    lease = capacity.claim('test', 'auto', mode='gpu', workload='execution', cpu_slots=4)
    assert lease.resources == Resources(4, 4000, 24000, 8000)
    assert lease.profile_id == 'automatic-cpu-share.v1'
    environment = lease.child_environment({})
    assert environment['SIM_PLATFORM_MEMORY_MIB'] == '4000'
    assert environment['SIM_PLATFORM_GPU_MEMORY_MIB'] == '24000'
    assert environment['SIM_PLATFORM_EPHEMERAL_STORAGE_MIB'] == '8000'
    snapshot = capacity.snapshot()
    assert snapshot['memory_used_mib'] == 4000 and snapshot['ephemeral_storage_used_mib'] == 8000
    assert snapshot['gpu_devices'][0]['memory_reserved_mib'] == 24000
    with pytest.raises(LeaseLostError):
        replace(lease, memory_mib=1).assert_current()
    lease.release()
    assert capacity.snapshot()['memory_used_mib'] == capacity.snapshot()['ephemeral_storage_used_mib'] == 0


def test_memory_and_storage_are_reserved_atomically_without_partial_gpu_or_cpu(pool):
    capacity, _ = pool
    first = capacity.claim('test', 'first', mode='cpu_shared', request=request(ram=7000, storage=15000))
    assert capacity.claim('test', 'ram-blocked', mode='gpu', request=request(ram=2000, vram=3000), timeout=0) is None
    assert capacity.claim('test', 'disk-blocked', mode='gpu', request=request(storage=2000, vram=3000), timeout=0) is None
    snapshot = capacity.snapshot()
    assert snapshot['cpu_used'] == 1 and snapshot['gpu_devices'][0]['memory_reserved_mib'] == 0
    assert snapshot['waiting'] == []
    first.release()


def test_external_memory_pressure_waits_without_allocating_other_resources(pool):
    capacity, availability = pool
    availability['ram'] = 500
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(capacity.claim, 'test', 'waiting', mode='gpu', request=request(vram=3000), timeout=3)
        deadline = time.monotonic() + 2
        while not capacity.snapshot()['waiting'] and time.monotonic() < deadline:
            time.sleep(.005)
        assert capacity.snapshot()['cpu_used'] == 0 and not pending.done()
        availability['ram'] = 8000
        lease = pending.result(2)
        lease.release()


@pytest.mark.parametrize('admission_attempt', [1, 2])
def test_automatic_whole_pool_waiter_is_budgeted_when_granted(pool, admission_attempt):
    # Single-GPU default: one execution takes every CPU slot and so the whole
    # free RAM/scratch share. Writes and allocations while it waits must not
    # leave it waiting for that exact amount to become free again.
    capacity, availability = pool
    slots = capacity.snapshot()['cpu_slots']
    blocker = capacity.claim('test', 'blocker', mode='gpu', request=request(vram=3000))
    ready, resume = threading.Event(), threading.Event()
    cancellation_checks = 0
    def cancelled():
        nonlocal cancellation_checks
        cancellation_checks += 1
        # The first callback precedes enqueueing; subsequent callbacks run
        # unlocked before admission. Control the race without scheduler sleeps.
        if cancellation_checks == admission_attempt + 1:
            ready.set()
            assert resume.wait(3)
        return False
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(capacity.claim, 'test', 'auto', mode='gpu', workload='execution',
                                  cpu_slots=slots, timeout=3, cancel=cancelled)
        try:
            assert ready.wait(2)
            queued = capacity.snapshot()['waiting'][0]
            assert (queued['memory_mib'], queued['ephemeral_storage_mib']) == (8000, 16000)
            availability.update(ram=7999, storage=15999)
            blocker.release()
        finally:
            resume.set()
        lease = pending.result(2)
    assert (lease.memory_mib, lease.ephemeral_storage_mib) == (7999, 15999)
    assert lease.profile_id == 'automatic-cpu-share.v1'
    lease.release()


@pytest.mark.parametrize('mode', ['cpu_shared', 'gpu'])
def test_first_admission_checks_current_headroom_for_explicit_profiles(pool, mode):
    capacity, availability = pool
    cancellation_checks = 0
    def cancelled():
        nonlocal cancellation_checks
        cancellation_checks += 1
        if cancellation_checks == 2:
            availability.update(ram=500, storage=500)
        return False
    lease = capacity.claim('test', 'explicit', mode=mode, cancel=cancelled, timeout=0,
                           request=request(vram=3000 if mode == 'gpu' else 0))
    assert lease is None
    assert capacity.snapshot()['active'] == []


def test_unsatisfiable_memory_waiter_does_not_hide_smaller_request(pool):
    capacity, _ = pool
    first = capacity.claim('test', 'first', mode='cpu_shared', request=request(ram=6000))
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(capacity.claim, 'test', 'large', mode='cpu_shared', request=request(ram=3000), timeout=3)
        deadline = time.monotonic() + 2
        while not capacity.snapshot()['waiting'] and time.monotonic() < deadline:
            time.sleep(.005)
        small = capacity.claim('test', 'small', mode='cpu_shared', request=request(ram=1000), timeout=0)
        assert small is not None and not pending.done()
        first.release()
        large = pending.result(2)
        small.release()
        large.release()


def test_impossible_requests_fail_before_queue_and_profiles_cannot_lower_minimum(pool):
    capacity, _ = pool
    for demand, mode in [(request(ram=8001), 'cpu_shared'), (request(storage=16001), 'cpu_shared'),
                         (request(vram=24001), 'gpu')]:
        with pytest.raises(CapacityUnavailable):
            capacity.claim('test', 'impossible', mode=mode, request=demand)
        assert capacity.snapshot()['waiting'] == []
    with pytest.raises(ValueError, match='minimum'):
        capacity.claim('test', 'lower', mode='gpu', request=request(vram=3000), minimum_gpu_memory_mib=16000)
    capacity.configure(task_gpu_memory_mib=2)
    with capacity.claim('test', 'auto-minimum', mode='gpu', minimum_gpu_memory_mib=16000) as lease:
        assert lease.gpu_memory_mib == 16000
    with pytest.raises(ValueError, match='trusted'):
        capacity.claim('test', 'forged-json', mode='gpu', request=request(vram=3000).to_dict())


def test_releasing_child_keeps_all_reservations_until_reaped(pool):
    capacity, _ = pool
    lease = capacity.claim('test', 'child', mode='gpu', request=request(vram=3000))
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], pass_fds=lease.pass_fds)
    try:
        with pytest.raises(InheritedLeaseBusy):
            lease.release()
        snapshot = capacity.snapshot()
        assert snapshot['active'][0]['state'] == 'releasing'
        assert snapshot['memory_used_mib'] == snapshot['ephemeral_storage_used_mib'] == 1000
        assert snapshot['gpu_devices'][0]['memory_reserved_mib'] == 3000
    finally:
        process.terminate()
        process.wait(timeout=5)
    lease.release()
    assert capacity.snapshot()['cpu_used'] == capacity.snapshot()['memory_used_mib'] == 0


def test_api_config_is_strict_atomic_persistent_and_auto_can_be_restored(pool):
    capacity, _ = pool
    app = FastAPI()
    mount_execution_capacity_api(app, capacity)
    with TestClient(app) as client:
        configured = client.put('/api/execution-capacity/config', json={
            'memory_mib': 6000, 'ephemeral_storage_mib': 12000, 'task_memory_mib': 2000,
            'task_ephemeral_storage_mib': 3000, 'task_gpu_memory_mib': 4000}).json()
        assert configured['memory_mib'] == 6000
        version = configured['configuration_version']
        for invalid in ({'memory_mib': 0}, {'task_memory_mib': True}, {'task_ephemeral_storage_mib': '3000'},
                        {'task_gpu_memory_mib': -1}, {'task_memory_mib': 7000}):
            assert client.put('/api/execution-capacity/config', json=invalid).status_code == 422
            assert capacity.snapshot()['configuration_version'] == version
    directory = capacity.directory
    capacity.close()
    reopened = ExecutionCapacity(directory).start()
    try:
        assert reopened.snapshot()['memory_mib'] == 6000
        assert reopened.snapshot()['task_gpu_memory_mib'] == 4000
        restored = reopened.configure(memory_mib='auto', ephemeral_storage_mib='auto', task_memory_mib='auto',
                                      task_ephemeral_storage_mib='auto', task_gpu_memory_mib='whole_device')
        assert restored['memory_mib'] == 8000 and restored['task_memory_mib'] == 'auto'
    finally:
        reopened.close()


def test_profile_binds_complete_resources_and_exact_execution_identity(tmp_path):
    path = tmp_path / 'profile.json'
    value = {'schema_version': 'execution-resource-profile.v1', 'id': 'groot-qualification.v1',
             'execution_identity': 'frozen-model-and-runner', 'resources': request(vram=16000).resources.to_dict(),
             'gpu_memory_policy': 'minimum'}
    path.write_text(json.dumps(value))
    profile = load_profile(path, execution_identity='frozen-model-and-runner', minimum_gpu_memory_mib=16000)
    assert profile.profile_sha256 == digest(value)
    with pytest.raises(ValueError, match='identity'):
        load_profile(path, execution_identity='different-model')
    with pytest.raises(ValueError, match='minimum'):
        load_profile(path, execution_identity='frozen-model-and-runner', minimum_gpu_memory_mib=16001)
    del value['resources']['memory_mib']
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='exactly'):
        load_profile(path, execution_identity='frozen-model-and-runner')
