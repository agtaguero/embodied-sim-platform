"""Real queue concurrency and shutdown use the resource pool, not fixed workers."""
import queue
import threading
import time

import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.worker_resources import DispatchPool, cpu_lease


def wait_until(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_dispatch_creates_workers_on_demand_and_uses_current_cpu_budget(tmp_path, monkeypatch):
    monkeypatch.setattr('local_platform.execution_capacity.service.available_slots', lambda: 4)
    monkeypatch.delenv('SIM_PLATFORM_DISPATCH_WORKERS', raising=False)
    capacity = ExecutionCapacity(tmp_path, cpu_slots=4).start()
    capacity.configure(4, [], task_cpu_slots=2)
    pending, stop, release = queue.Queue(), threading.Event(), threading.Event()
    started, finished = [], []

    def execute(identifier):
        with cpu_lease(capacity, 'worker_test', identifier, cancel=stop.is_set) as lease:
            started.append(identifier)
            assert lease.child_environment()['OMP_NUM_THREADS'] == '2'
            assert release.wait(5)
            finished.append(identifier)

    pool = DispatchPool(pending, execute, capacity, stop, 'test-cpu-pool').start()
    try:
        assert not pool.workers
        for number in range(4):
            pending.put(str(number))
        wait_until(lambda: len(started) == 2)
        assert capacity.snapshot()['cpu_used'] == 4
        assert len(pool.workers) == 2
        release.set()
        wait_until(lambda: len(finished) == 4 and not pool.workers)
        assert capacity.snapshot()['active_count'] == 0
    finally:
        release.set()
        pool.close()
        capacity.close()


def test_shutdown_cancels_resource_waiters_and_joins_workers(tmp_path, monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_DISPATCH_WORKERS', '3')
    capacity = ExecutionCapacity(tmp_path, cpu_slots=1).start()
    capacity.configure(1, [])
    pending, stop = queue.Queue(), threading.Event()
    blocker = capacity.claim('test', 'blocker', mode='cpu_shared')
    pool = DispatchPool(pending, lambda item: capacity.claim('test', item, mode='cpu_shared', cancel=stop.is_set),
                        capacity, stop, 'test-waiting-pool').start()
    try:
        pending.put('waiting')
        wait_until(lambda: capacity.snapshot()['waiting_count'] == 1)
        pool.close()
        assert not pool.thread.is_alive() and not pool.workers
        assert capacity.snapshot()['waiting_count'] == 0
    finally:
        blocker.release()
        capacity.close()


def test_bad_dispatch_setting_fails_before_accepting_work(tmp_path, monkeypatch):
    capacity = ExecutionCapacity(tmp_path, cpu_slots=1).start()
    monkeypatch.setenv('SIM_PLATFORM_DISPATCH_WORKERS', 'zero')
    pending = queue.Queue()
    pending.put('first')
    pool = DispatchPool(pending, lambda _: None, capacity, threading.Event(), 'bad-setting')
    try:
        with pytest.raises(ValueError, match='positive integer'):
            pool.start()
        assert pool.thread.ident is None
        assert pending.get_nowait() == 'first'
    finally:
        capacity.close()


def test_gpu_backlog_does_not_fill_dispatchers_and_block_cpu_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr('local_platform.execution_capacity.service.available_slots', lambda: 4)
    monkeypatch.delenv('SIM_PLATFORM_DISPATCH_WORKERS', raising=False)
    capacity = ExecutionCapacity(tmp_path, cpu_slots=4).start()
    capacity.configure(4, [])
    pending, stop, release_gpu = queue.Queue(), threading.Event(), threading.Event()
    started = []

    def execute(identifier):
        started.append(identifier)
        if identifier.startswith('gpu'):
            assert release_gpu.wait(5)

    pool = DispatchPool(pending, execute, capacity, stop, 'mixed-jobs',
                        resource_mode=lambda item: 'gpu' if item.startswith('gpu') else 'cpu_shared').start()
    try:
        for number in range(8):
            pending.put('gpu-' + str(number))
        pending.put('cpu')
        wait_until(lambda: 'cpu' in started)
        assert sum(item.startswith('gpu') for item in started) == 1
    finally:
        release_gpu.set()
        pool.close()
        capacity.close()


@pytest.mark.parametrize('cpu_slots,gpu_count',[(1,1),(2,2),(2,4)])
def test_all_gpu_workers_waiting_for_memory_do_not_block_cpu_jobs(tmp_path,monkeypatch,cpu_slots,gpu_count):
    monkeypatch.setattr('local_platform.execution_capacity.service.available_slots',lambda:cpu_slots)
    monkeypatch.delenv('SIM_PLATFORM_DISPATCH_WORKERS',raising=False)
    devices=[{'index':i,'uuid':'GPU-'+str(i),'name':'fixture','memory_total_mib':24000,
              'memory_free_mib':1} for i in range(gpu_count)]
    monkeypatch.setattr('local_platform.execution_capacity.gpu.discover',lambda:devices)
    capacity=ExecutionCapacity(tmp_path).start()
    pending,stop,cpu_started,release_cpu=queue.Queue(),threading.Event(),threading.Event(),threading.Event()
    def mode(identifier):
        return 'gpu' if identifier.startswith('gpu') else 'cpu_shared'
    def execute(identifier):
        lease=capacity.claim('memory_wait',identifier,mode=mode(identifier),cancel=stop.is_set)
        if lease is not None:
            with lease:
                assert identifier=='cpu'
                cpu_started.set()
                assert release_cpu.wait(5)
    pool=DispatchPool(pending,execute,capacity,stop,'low-memory-gpus',resource_mode=mode).start()
    try:
        for number in range(gpu_count+1):
            pending.put('gpu-'+str(number))
        wait_until(lambda:capacity.snapshot()['waiting_count']==min(cpu_slots,gpu_count))
        pending.put('cpu')
        assert cpu_started.wait(5)
        snapshot=capacity.snapshot()
        assert snapshot['cpu_used']==1 and snapshot['waiting_count']==min(cpu_slots,gpu_count)
        assert len(pool.workers)==min(cpu_slots,gpu_count)+1
    finally:
        release_cpu.set()
        pool.close()
        assert not capacity.snapshot()['active'] and not capacity.snapshot()['waiting']
        capacity.close()


def test_a_finished_worker_wakes_the_dispatcher_without_polling(tmp_path, monkeypatch):
    from local_platform import worker_resources
    monkeypatch.setenv('SIM_PLATFORM_DISPATCH_WORKERS', '1')
    monkeypatch.setattr(worker_resources, '_RECHECK_SECONDS', 30)  # Only events may dispatch.
    capacity = ExecutionCapacity(tmp_path).start()
    pending, stop, release = queue.Queue(), threading.Event(), threading.Event()
    started = []

    def execute(identifier):
        started.append(identifier)
        if identifier == 'first':
            assert release.wait(5)

    pool = DispatchPool(pending, execute, capacity, stop, 'event-driven').start()
    try:
        pending.put('first')
        pending.put('second')
        wait_until(lambda: started == ['first'])
        release.set()
        wait_until(lambda: started == ['first', 'second'])
    finally:
        release.set()
        pool.close()
        capacity.close()


def test_unavailable_or_failing_pool_neither_dispatches_nor_stops_the_dispatcher(tmp_path, monkeypatch):
    from local_platform import worker_resources
    monkeypatch.delenv('SIM_PLATFORM_DISPATCH_WORKERS', raising=False)
    monkeypatch.setattr(worker_resources, '_RECHECK_SECONDS', .02)
    capacity = ExecutionCapacity(tmp_path).start()
    pending, stop, started = queue.Queue(), threading.Event(), []
    pool = DispatchPool(pending, started.append, capacity, stop, 'unavailable-pool').start()
    original = capacity.snapshot
    states = iter([{'cpu_slots': None, 'task_cpu_slots': None, 'gpu_devices': []}, RuntimeError('pool read failed')])

    def snapshot():
        state = next(states, None)
        if state is None:
            return original()
        if isinstance(state, Exception):
            raise state
        return state
    monkeypatch.setattr(capacity, 'snapshot', snapshot)
    try:
        pending.put('job')
        wait_until(lambda: started == ['job'])  # Dispatched once the pool is readable again.
        assert pool.thread.is_alive()
    finally:
        pool.close()
        capacity.close()


def test_remote_dispatch_uses_configured_controller_budget_without_local_gpu_limit(tmp_path):
    from types import SimpleNamespace
    capacity = ExecutionCapacity(tmp_path, cpu_slots=1).start()
    capacity.configure(gpu_devices=[])
    capacity.cluster_execution = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(dispatch_workers=3)))
    pending, stop, release = queue.Queue(), threading.Event(), threading.Event()
    started = []
    def execute(identifier):
        started.append(identifier)
        assert release.wait(5)
    pool = DispatchPool(pending, execute, capacity, stop, 'remote-workers', resource_mode='gpu', workload='execution').start()
    try:
        for identifier in range(4):
            pending.put(str(identifier))
        wait_until(lambda: len(started) == 3)
        assert len(pool.workers) == 3 and capacity.snapshot()['cpu_used'] == 0
        release.set()
        wait_until(lambda: len(started) == 4)
    finally:
        release.set()
        pool.close()
        capacity.close()


def test_unreadable_deferred_item_leaves_unrelated_work_runnable(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.worker_resources._RECHECK_SECONDS", .05)
    capacity = ExecutionCapacity(tmp_path, cpu_slots=1).start()
    pending, stop, failed, restored = queue.Queue(), threading.Event(), threading.Event(), threading.Event()
    ran = []

    def current():
        if not restored.is_set():
            failed.set()
            raise OSError("fixture publication state temporarily unreadable")
        return True

    pool = DispatchPool(pending, ran.append, capacity, stop, "publication-state").start()
    try:
        pool.defer_publication("publication", 0, current)
        assert failed.wait(2)
        pending.put("independent")
        wait_until(lambda: ran == ["independent"])
        assert "publication" in pool.deferred
        restored.set()
        wait_until(lambda: ran == ["independent", "publication"])
    finally:
        restored.set()
        pool.close()
        capacity.close()


def test_deferred_publication_state_read_backs_off_and_drops_retired_work(monkeypatch):
    from types import SimpleNamespace

    clock, reads = [100.], []
    monkeypatch.setattr("local_platform.worker_resources.time", SimpleNamespace(monotonic=lambda: clock[0]))
    pending = queue.Queue()
    pool = DispatchPool(pending, lambda _: None, None, threading.Event(), "publication-state")

    def current():
        reads.append(clock[0])
        if len(reads) < 6:
            raise OSError("fixture publication state is temporarily unavailable")
        return False

    pool.defer_publication("waiting", 2, current)
    pending.get_nowait()  # The deferred entry wakes the dispatcher once.
    for index, due in enumerate((102, 106, 114, 130, 162, 222)):
        clock[0] = due - 0.5
        pool._resume_publications()
        assert len(reads) == index
        clock[0] = due
        pool._resume_publications()
        assert reads[-1] == due
    assert pending.empty() and not pool.deferred
