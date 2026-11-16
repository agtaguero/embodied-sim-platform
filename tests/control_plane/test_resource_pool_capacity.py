"""Automatic process resource pools and mixed CPU/GPU task reservations."""
from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from local_platform.execution_capacity import CapacityUnavailable, ExecutionCapacity
from local_platform.execution_capacity import gpu, service
from local_platform.native import cpu_resources as cpu
from local_platform.native.cpu_resources import assigned_cpu_threads
from local_platform.execution_capacity.configuration import dispatch_workers


@pytest.fixture
def detected(monkeypatch):
    monkeypatch.setattr(service, 'available_slots', lambda: 8)
    devices = [{'index': i + 3, 'uuid': f'GPU-00000000-0000-0000-0000-{i:012d}',
                'name': 'allocated', 'memory_total_mib': 24000, 'memory_free_mib': 22000}
               for i in range(4)]
    monkeypatch.setattr(gpu, 'discover', lambda: devices)
    return devices


@pytest.mark.parametrize('count', [0, 1, 4])
def test_new_instances_discover_cpu_and_gpu_without_machine_configuration(tmp_path, detected, count):
    del detected[count:]
    value = ExecutionCapacity(tmp_path).start()
    try:
        snapshot = value.snapshot()
        assert snapshot['cpu_policy'] == snapshot['gpu_policy'] == 'auto'
        assert snapshot['cpu_slots'] == 8 and len(snapshot['gpu_devices']) == count
        assert dispatch_workers(snapshot) == 8
        if count:
            lease = value.claim('test', 'gpu', mode='gpu', timeout=0)
            assert lease.gpu_uuid == detected[0]['uuid']
            lease.release()
        else:
            with pytest.raises(CapacityUnavailable, match='GPU pool'):
                value.claim('test', 'gpu', mode='gpu')
        assert not value.snapshot()['waiting']
    finally:
        value.close()


def test_cpu_and_gpu_jobs_share_cpu_budget_and_reuse_reaped_reservations(tmp_path, detected):
    value = ExecutionCapacity(tmp_path).start()
    try:
        value.configure(task_cpu_slots=2)
        assert dispatch_workers(value.snapshot()) == 4
        cpu_job = value.claim('test', 'cpu', mode='cpu_shared')
        first = value.claim('test', 'first-gpu', mode='gpu')
        second = value.claim('test', 'second-gpu', mode='gpu')
        other_cpu = value.claim('test', 'other-cpu', mode='cpu_shared')
        assert first.gpu_uuid != second.gpu_uuid
        assert value.snapshot()['cpu_used'] == 8 and value.snapshot()['cpu_available'] == 0
        assert value.claim('test', 'full', mode='gpu', timeout=0) is None
        assert value.claim('test', 'exclusive', mode='exclusive', timeout=0) is None
        first.release()
        reused = value.claim('test', 'replacement', mode='gpu', timeout=0)
        assert reused.gpu_uuid == first.gpu_uuid and reused.cpu_slots == 2
        environment = cpu_job.child_environment({'CUDA_VISIBLE_DEVICES': first.gpu_uuid,
                                                 'SIM_PLATFORM_ASSIGNED_GPU': first.gpu_uuid,
                                                 'OMP_NUM_THREADS': '999'})
        assert environment['CUDA_VISIBLE_DEVICES'] == '' and 'SIM_PLATFORM_ASSIGNED_GPU' not in environment
        assert {environment[name] for name in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'LP_NUM_THREADS',
                                               'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS')} == {'2'}
        assert assigned_cpu_threads(environment) == 2
        for lease in (cpu_job, second, other_cpu, reused):
            lease.release()
        assert value.snapshot()['cpu_used'] == 0
    finally:
        value.close()


def test_gpu_waiter_does_not_block_available_cpu_capacity(tmp_path, detected):
    del detected[1:]
    value = ExecutionCapacity(tmp_path).start()
    value.configure(4, task_cpu_slots=2)
    first = value.claim('test', 'gpu-running', mode='gpu')
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(value.claim, 'test', 'gpu-waiting', mode='gpu', timeout=3)
            deadline = time.monotonic() + 2
            while not value.snapshot()['waiting'] and time.monotonic() < deadline:
                time.sleep(.005)
            assert value.snapshot()['waiting'][0]['run_id'] == 'gpu-waiting'
            cpu_job = value.claim('test', 'cpu-later', mode='cpu_shared', timeout=0)
            assert cpu_job is not None and not pending.done()
            first.release()
            replacement = pending.result(2)
            assert replacement.gpu_uuid == first.gpu_uuid
            assert value.snapshot()['cpu_used'] == 4
            cpu_job.release()
            replacement.release()
    finally:
        first.release()
        value.close()


def test_auto_configuration_tracks_relocation_and_manual_cpu_cap_cannot_escape_allocation(tmp_path, detected, monkeypatch):
    value = ExecutionCapacity(tmp_path).start()
    value.configure(32, [detected[1]['uuid']], task_cpu_slots=2)
    assert value.snapshot()['cpu_slots'] == 8
    value.close()
    monkeypatch.setattr(service, 'available_slots', lambda: 4)
    relocated = ExecutionCapacity(tmp_path).start()
    try:
        snapshot = relocated.snapshot()
        assert snapshot['cpu_policy'] == snapshot['gpu_policy'] == 'manual'
        assert snapshot['cpu_slots'] == 4 and snapshot['configured_cpu_slots'] == 32
        reset = relocated.configure('auto', 'auto')
        assert reset['cpu_policy'] == reset['gpu_policy'] == 'auto'
        assert reset['cpu_slots'] == 4 and reset['configured_cpu_slots'] is None
        assert len(reset['gpu_devices']) == 4
        with pytest.raises(CapacityUnavailable, match='CPU request'):
            relocated.claim('test', 'impossible', mode='cpu_shared', cpu_slots=5)
        assert not relocated.snapshot()['waiting']
        with pytest.raises(ValueError, match='Per-task'):
            relocated.configure(task_cpu_slots=5)
    finally:
        relocated.close()


def _cgroup_fixture(tmp_path, *, unified, group, root='/'):
    mount = tmp_path / 'allocation'
    mount.mkdir()
    cgroups = tmp_path / 'cgroup'
    cgroups.write_text(f'0::{group}\n' if unified else f'3:cpu,cpuacct:{group}\n')
    mounts = tmp_path / 'mountinfo'
    filesystem = 'cgroup2 cgroup rw' if unified else 'cgroup cgroup rw,cpu,cpuacct'
    mounts.write_text(f'1 0 0:1 {root} {mount} rw - {filesystem}\n')
    return mount, cgroups, mounts


def test_v2_cgroup_and_parent_quotas_are_intersected_with_affinity(tmp_path, monkeypatch):
    mount, groups, mounts = _cgroup_fixture(tmp_path, unified=True, group='/pod/task')
    (mount / 'pod/task').mkdir(parents=True)
    (mount / 'cpu.max').write_text('max 100000')
    (mount / 'pod/cpu.max').write_text('250000 100000')
    (mount / 'pod/task/cpu.max').write_text('400000 100000')
    assert cpu.quota_limits(groups, mounts) == [4, 2]
    monkeypatch.setattr(cpu, 'quota_limits', lambda: [4, 2])
    monkeypatch.setattr(cpu.os, 'sched_getaffinity', lambda _: set(range(12)))
    assert cpu.available_slots() == 2
    monkeypatch.setattr(cpu.os, 'sched_getaffinity', lambda _: {7})
    assert cpu.available_slots() == 1


def test_v1_cgroup_remounted_root_and_fractional_cpu(tmp_path):
    mount, groups, mounts = _cgroup_fixture(tmp_path, unified=False, group='/docker/task', root='/docker')
    (mount / 'task').mkdir()
    (mount / 'cpu.cfs_quota_us').write_text('-1')
    (mount / 'cpu.cfs_period_us').write_text('100000')
    (mount / 'task/cpu.cfs_quota_us').write_text('50000')
    (mount / 'task/cpu.cfs_period_us').write_text('100000')
    assert cpu.quota_limits(groups, mounts) == [1]


def test_cgroup_namespace_root_uses_mount_allocation(tmp_path):
    mount, groups, mounts = _cgroup_fixture(tmp_path, unified=True, group='/', root='/host/pod')
    (mount / 'cpu.max').write_text('300000 100000')
    assert cpu.quota_limits(groups, mounts) == [3]


def test_invalid_cpu_quota_is_not_silently_expanded_to_host(tmp_path):
    mount, groups, mounts = _cgroup_fixture(tmp_path, unified=True, group='/')
    (mount / 'cpu.max').write_text('garbage')
    with pytest.raises(ValueError):
        cpu.quota_limits(groups, mounts)


@pytest.mark.parametrize('environment', [{'SIM_PLATFORM_CPU_THREADS': '0'}, {'SIM_PLATFORM_CPU_THREADS': '1.5'},
                                        {'SIM_PLATFORM_CPU_THREADS': '2', 'SIM_PLATFORM_CPU_SLOTS': '4'}])
def test_worker_rejects_invalid_or_inconsistent_cpu_assignment(environment):
    with pytest.raises(ValueError):
        assigned_cpu_threads(environment)
