"""N-resource budgets, atomic schema migration and allocated-device boundaries."""
import json
import sqlite3
from types import SimpleNamespace

from fastapi import FastAPI
import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.execution_capacity import gpu
from local_platform.execution_capacity.api import mount_execution_capacity_api
from local_platform.execution_capacity.configuration import dispatch_workers
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def devices(monkeypatch):
    values = [{'index': i + 4, 'uuid': f'GPU-00000000-0000-0000-0000-{i:012d}',
               'name': 'allocated GPU', 'memory_total_mib': 24000, 'memory_free_mib': 1024}
              for i in range(4)]
    monkeypatch.setattr(gpu, 'discover', lambda: values)
    return values


def test_four_cpu_slots_and_four_gpus_are_independently_enforced_and_persisted(tmp_path, devices):
    capacity = ExecutionCapacity(tmp_path).start()
    try:
        configured = capacity.configure(4, [device['uuid'] for device in devices], 512)
        assert configured['configuration_version'] == 2
        assert capacity.configure(4, [4, 5, 6, 7], 512)['configuration_version'] == 2
        cpus = [capacity.claim('test', f'cpu-{i}', mode='cpu_shared', timeout=0) for i in range(4)]
        assert all(cpus)
        assert capacity.claim('test', 'cpu-full', mode='cpu_shared', timeout=0) is None
        assert capacity.claim('test', 'gpu-during-cpu', mode='gpu', timeout=0) is None  # CPU pool is full
        for lease in cpus:
            lease.release()
        gpus = [capacity.claim('test', f'gpu-{i}', mode='gpu', timeout=0) for i in range(4)]
        assert all(gpus)
        assert {lease.gpu_uuid for lease in gpus} == {row['uuid'] for row in devices}
        assert capacity.claim('test', 'gpu-full', mode='gpu', timeout=0) is None
        assert capacity.claim('test', 'exclusive', timeout=0) is None
        for lease in gpus:
            lease.release()
        capacity.configure(4, gpu_min_free_memory_mib=2048)
        assert capacity.claim('test', 'low-memory', mode='gpu', timeout=0) is None
        capacity.configure(4, gpu_min_free_memory_mib=0)
        with capacity.claim('test', 'threshold-disabled', mode='gpu', timeout=0):
            pass
    finally:
        capacity.close()
    reopened = ExecutionCapacity(tmp_path).start()
    try:
        actual = reopened.snapshot()
        assert actual['cpu_slots'] == 4 and len(actual['gpu_devices']) == 4
        assert actual['gpu_min_free_memory_mib'] == 0
    finally:
        reopened.close()


def old_database(directory):
    with sqlite3.connect(directory / 'execution-capacity.sqlite3') as db:
        db.executescript('''CREATE TABLE capacity_config(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            cpu_slots INTEGER NOT NULL CHECK(cpu_slots IN (1,2)),version INTEGER NOT NULL);
            INSERT INTO capacity_config VALUES(1,2,7);''')


def test_existing_config_migration_preserves_budget_and_version(tmp_path):
    old_database(tmp_path)
    capacity = ExecutionCapacity(tmp_path).start()
    try:
        actual = capacity.snapshot()
        assert (actual['cpu_slots'], actual['configuration_version'], actual['gpu_min_free_memory_mib']) == (2, 7, 2048)
        assert capacity.configure(16)['configuration_version'] == 8
        with pytest.raises(sqlite3.IntegrityError):
            capacity._db.execute('UPDATE capacity_config SET cpu_slots=0')
        with pytest.raises(sqlite3.IntegrityError):
            capacity._db.execute('UPDATE capacity_config SET gpu_min_free_memory_mib=-1')
    finally:
        capacity.close()


def test_config_migration_rolls_back_before_ownership_on_failure(tmp_path, monkeypatch):
    old_database(tmp_path)
    capacity = ExecutionCapacity(tmp_path)
    original = capacity._migrate_capacity_config
    def fail_after_migration():
        original()
        raise RuntimeError('injected startup failure')
    monkeypatch.setattr(capacity, '_migrate_capacity_config', fail_after_migration)
    with pytest.raises(RuntimeError, match='injected'):
        capacity.start()
    with sqlite3.connect(capacity.database_path) as db:
        assert db.execute('SELECT * FROM capacity_config').fetchone() == (1, 2, 7)
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='capacity_config_next'").fetchone()
    reopened = ExecutionCapacity(tmp_path).start()
    try:
        assert reopened.configure(8)['cpu_slots'] == 8
    finally:
        reopened.close()


def test_api_accepts_n_resources_and_rejects_coercion_atomically(tmp_path, devices):
    capacity = ExecutionCapacity(tmp_path).start()
    app = FastAPI()
    mount_execution_capacity_api(app, capacity)
    try:
        with authenticated_client(app) as client:
            response = client.put('/api/execution-capacity/config', json={
                'cpu_slots': 8, 'gpu_devices': [4, 5, 6, 7], 'gpu_min_free_memory_mib': 512})
            assert response.status_code == 200 and response.json()['gpu_min_free_memory_mib'] == 512
            before = capacity.snapshot()
            invalid_requests = [{'cpu_slots': value} for value in (0, -1, True, '8', 8.0, 2**63)]
            invalid_requests += [{'cpu_slots': 8, 'gpu_min_free_memory_mib': value}
                                 for value in (-1, True, '512', 1.5, 2**63)]
            invalid_requests += [{'cpu_slots': 8, 'gpu_devices': value}
                                 for value in ([True], [4.0], [-1], ['4'], [4, devices[0]['uuid']], ['MIG-abc'])]
            for invalid in invalid_requests:
                assert client.put('/api/execution-capacity/config', json=invalid).status_code == 422, invalid
                assert capacity.snapshot()['configuration_version'] == before['configuration_version']
            assert client.put('/api/execution-capacity/config', json={'cpu_slots': 12}).json()['gpu_min_free_memory_mib'] == 512
    finally:
        capacity.close()


@pytest.mark.parametrize('setting,expected', [('all', [0, 1, 2]), ('none', []), ('void', []), ('', []),
                                            ('GPU-a,GPU-c', [0, 2]), ('MIG-a', []),
                                            ('0:0', []), ('1,MIG-a', []), ('1,unknown', [])])
def test_nvidia_allocation_is_a_whole_gpu_boundary(monkeypatch, setting, expected):
    values = [{'index': i, 'uuid': f'GPU-{name}'} for i, name in enumerate('abc')]
    monkeypatch.setenv('NVIDIA_VISIBLE_DEVICES', setting)
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    assert [row['index'] for row in gpu._visible_devices(values)] == expected


@pytest.mark.parametrize('allocation,uuids', [('1', ['GPU-b']), ('1,3', ['GPU-b', 'GPU-d']),
                                            ('1,GPU-d', ['GPU-b', 'GPU-d'])])
def test_host_numeric_allocation_trusts_container_enumeration(monkeypatch, allocation, uuids):
    # A host GPU selected as 1 is enumerated as index0 inside this container.
    values = [{'index': i, 'uuid': uuid} for i, uuid in enumerate(uuids)]
    monkeypatch.setenv('NVIDIA_VISIBLE_DEVICES', allocation)
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    assert gpu._visible_devices(values) == values
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    monkeypatch.setattr(gpu, '_cuda_visible_uuids', lambda: {uuids[0]})
    assert gpu._visible_devices(values) == values[:1]
    monkeypatch.setattr(gpu, '_cuda_visible_uuids', lambda: {'GPU-e'})
    assert gpu._visible_devices(values) == []


def test_remapped_container_gpu_can_be_selected_by_local_index_or_uuid(monkeypatch):
    monkeypatch.setenv('NVIDIA_VISIBLE_DEVICES', '1')
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    monkeypatch.setattr(gpu.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout='0, GPU-b, allocated GPU, 24000, 22000, None\n'))
    assert gpu.select([0])[0]['uuid'] == 'GPU-b'
    assert gpu.select(['GPU-b'])[0]['index'] == 0
    with pytest.raises(ValueError, match='unavailable'):
        gpu.select([1])


def test_cdi_requires_a_declared_allocation_and_matching_driver_views(monkeypatch):
    devices = [{"index": 0, "uuid": "GPU-a"}]
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "void")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(gpu, "_cuda_visible_uuids", lambda: {"GPU-a"})
    monkeypatch.delenv("SIM_PLATFORM_CONTAINER_GPU_COUNT", raising=False)
    assert gpu._visible_devices(devices) == []
    monkeypatch.setenv("SIM_PLATFORM_CONTAINER_GPU_COUNT", "1")
    assert gpu._visible_devices(devices) == devices
    assert gpu._visible_devices(devices + [{"index": 1, "uuid": "GPU-b"}]) == []
    monkeypatch.setattr(gpu, "_cuda_visible_uuids", lambda: {"GPU-b"})
    assert gpu._visible_devices(devices) == []
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.setattr(gpu, "_cuda_visible_uuids", lambda: pytest.fail("Explicitly disabled CUDA was probed"))
    assert gpu._visible_devices(devices) == []
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "none")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES")
    assert gpu._visible_devices(devices) == []


def test_cuda_ordinals_resolve_to_uuid_and_intersect_container_allocation(monkeypatch):
    values = [{'index': 4, 'uuid': 'GPU-a'}, {'index': 8, 'uuid': 'GPU-b'}]
    monkeypatch.setenv('NVIDIA_VISIBLE_DEVICES', 'GPU-b')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    # Logical cuda:0 belongs to physical index8, not nvidia-smi index0.
    monkeypatch.setattr(gpu, '_cuda_visible_uuids', lambda: {'GPU-b'})
    assert gpu._visible_devices(values) == [values[1]]
    monkeypatch.setattr(gpu, '_cuda_visible_uuids', lambda: {'GPU-a'})
    assert gpu._visible_devices(values) == []


def test_uuid_masks_do_not_need_driver_ordinal_resolution(monkeypatch):
    values = [{'index': 4, 'uuid': 'GPU-a'}, {'index': 8, 'uuid': 'GPU-b'}]
    monkeypatch.delenv('NVIDIA_VISIBLE_DEVICES', raising=False)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', 'GPU-b')
    monkeypatch.setattr(gpu, '_cuda_visible_uuids', lambda: pytest.fail('UUID needs no ordinal lookup'))
    assert gpu._visible_devices(values) == [values[1]]
    for invalid in ('', '-1', 'GPU-unknown,GPU-b', 'GPU-b,GPU-b'):
        monkeypatch.setenv('CUDA_VISIBLE_DEVICES', invalid)
        assert gpu._visible_devices(values) == []


@pytest.mark.parametrize('memory,recovery',[('24000, 0','Reset'),('N/A, N/A','[Unknown Error]')])
def test_uuid_mask_preserves_healthy_peer_of_known_faulted_gpu(monkeypatch,memory,recovery):
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','GPU-a,GPU-b')
    monkeypatch.setenv('NVIDIA_VISIBLE_DEVICES','GPU-a,GPU-b')
    monkeypatch.setattr(gpu.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout=(
        f'0, GPU-a, faulted, {memory}, {recovery}\n'
        '1, GPU-b, healthy, 24000, 22000, None\n')))
    healthy=gpu.discover()
    assert [row['uuid'] for row in healthy]==['GPU-b']
    assert healthy[0]['memory_free_mib']==22000
    assert 'recovery' not in healthy[0]
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','GPU-a,GPU-b,GPU-c')
    with pytest.raises(OSError,match='No healthy'):
        gpu.discover()
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','GPU-a')
    with pytest.raises(OSError,match='No healthy'):
        gpu.discover()


def test_driver_uuid_query_rejects_failed_or_malformed_results(monkeypatch):
    monkeypatch.setattr(gpu.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
    with pytest.raises(OSError, match='UUID query'):
        gpu._cuda_visible_uuids()
    for invalid in ('{}', '[1]', '["arbitrary-device"]'):
        monkeypatch.setattr(gpu.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=invalid))
        with pytest.raises(ValueError):
            gpu._cuda_visible_uuids()
    monkeypatch.setattr(gpu.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(['GPU-abcd'])))
    assert gpu._cuda_visible_uuids() == {'GPU-abcd'}


@pytest.mark.parametrize('value', ['', '0', '-1', '2.0', 'true', ' 3'])
def test_dispatch_worker_configuration_rejects_nonpositive_or_coerced_values(monkeypatch, value):
    monkeypatch.setenv('SIM_PLATFORM_DISPATCH_WORKERS', value)
    with pytest.raises(ValueError, match='positive integer'):
        dispatch_workers()


def test_both_real_queues_use_configured_dispatch_workers(tmp_path, monkeypatch):
    import threading
    import time
    from local_platform.app.factory import create_app
    from tests.control_plane.test_execution_capacity_lifecycle import _close_connections
    monkeypatch.setenv('SIM_PLATFORM_DISPATCH_WORKERS', '4')
    app = create_app(tmp_path)
    gate, lock, started = threading.Event(), threading.Lock(), []
    def work(item):
        with lock:
            started.append(item)
        assert gate.wait(5)
    monkeypatch.setattr(app.state.manager, '_dispatch_run', work)
    monkeypatch.setattr(app.state.generation, '_dispatch_one', work)
    try:
        with authenticated_client(app):
            pools = [app.state.manager.dispatch_pool, app.state.generation.dispatch_pool]
            assert all(not pool.workers for pool in pools)  # No idle per-slot threads.
            try:
                for index, pool in enumerate(pools):
                    for item in range(5):
                        pool.queue.put(f'{index}-{item}')
                deadline = time.monotonic() + 3
                while len(started) < 8 and time.monotonic() < deadline:
                    time.sleep(.01)
                assert len(started) == 8 and all(len(pool.workers) == 4 for pool in pools)
                assert all(thread.is_alive() for pool in pools for thread in pool.workers)
            finally:
                gate.set()
        assert not any(pool.thread.is_alive() or pool.workers for pool in pools)
    finally:
        gate.set()
        _close_connections(app)
