"""Shutdown retains ownership until real dispatch workers and children exit."""
import fcntl
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from local_platform.data_assets.acquisition import OfficialAcquisitionService
from local_platform.data_assets.composition import DatasetCompositionService
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.data_assets.service import DataAssetService
from local_platform.generation_control.service import GenerationService
from local_platform.worker_resources import cpu_lease, reap_process


def wait_until(predicate):
    deadline=time.monotonic()+5
    while not predicate():
        assert time.monotonic()<deadline
        time.sleep(.01)


@pytest.fixture(params=[DatasetCompositionService,OfficialAcquisitionService])
def dispatcher(request,tmp_path,execution_capacity):
    assets=DataAssetService(tmp_path/'assets')
    generation=None
    if request.param is DatasetCompositionService:
        manager=SimpleNamespace(directory=tmp_path/'generation',compute_lock=execution_capacity)
        generation=GenerationService(manager,lambda:[])
        bridge=PublishedDatasetAssets(assets,generation)
        bridge.start()
        service=DatasetCompositionService(assets,bridge)
    else:
        service=OfficialAcquisitionService(assets,tmp_path/'assets',capacity=execution_capacity)
    release=threading.Event()
    try:
        yield service,release,execution_capacity
    finally:
        release.set()
        service.close()
        if generation is not None:
            generation.close()
        assets.close()


def start_blocked_worker(service,release,monkeypatch):
    entered=threading.Event()
    def execute(identifier):
        with cpu_lease(service.capacity,'shutdown_test',identifier,cancel=service.stop.is_set):
            entered.set()
            assert release.wait(5)
    monkeypatch.setattr(service,'_execute',execute)
    service.start()
    service.queue.put('blocked')
    assert entered.wait(5)
    return service.dispatch_pool


def test_timed_out_close_retains_thread_and_exclusive_lease_until_retry(dispatcher,monkeypatch):
    service,release,capacity=dispatcher
    pool=start_blocked_worker(service,release,monkeypatch)
    close=pool.close
    monkeypatch.setattr(pool,'close',lambda:close(timeout=.02))
    thread,lease,path=service.thread,service.lease,service.root/'worker.lock'
    with pytest.raises(RuntimeError,match='active workers; resource ownership must be retained'):
        service.close()
    assert service.stop.is_set()
    assert service.thread is thread and service.dispatch_pool is pool
    assert service.lease is lease and not lease.closed
    assert capacity.snapshot()['active_count']==1
    with path.open('a') as contender:
        with pytest.raises(BlockingIOError):
            fcntl.flock(contender,fcntl.LOCK_EX|fcntl.LOCK_NB)
        release.set()
        wait_until(lambda:not pool.workers)
        service.close()
        assert service.thread is None and service.lease is None and lease.closed
        assert capacity.snapshot()['active_count']==0
        fcntl.flock(contender,fcntl.LOCK_EX|fcntl.LOCK_NB)


def test_successful_shutdown_clears_thread_and_releases_lease(dispatcher,monkeypatch):
    service,release,capacity=dispatcher
    pool=start_blocked_worker(service,release,monkeypatch)
    lease,path=service.lease,service.root/'worker.lock'
    release.set()
    service.close()
    assert service.thread is None and service.dispatch_pool is None
    assert service.lease is None and lease.closed
    assert not pool.thread.is_alive() and not pool.workers
    assert capacity.snapshot()['active_count']==0
    with path.open('a') as contender:
        fcntl.flock(contender,fcntl.LOCK_EX|fcntl.LOCK_NB)
    service.close()


def test_shutdown_escalates_child_before_releasing_worker_and_capacity(dispatcher,monkeypatch):
    service,_,capacity=dispatcher
    entered=threading.Event()
    children=[]
    lock=(service.lock if isinstance(service,DatasetCompositionService) else service.assets.repository.lock)
    def execute(identifier):
        with cpu_lease(capacity,'shutdown_child',identifier,cancel=service.stop.is_set) as lease:
            process=subprocess.Popen([sys.executable,'-u','-c',
                'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print("ready",flush=True); time.sleep(30)'],
                stdout=subprocess.PIPE,text=True,start_new_session=True,pass_fds=lease.pass_fds,
                env=lease.child_environment())
            children.append(process)
            with lock:
                service.processes[identifier]=process
            try:
                assert process.stdout.readline().strip()=='ready'
                entered.set()
                process.wait(timeout=10)
            finally:
                reap_process(process)
                process.stdout.close()
                with lock:
                    service.processes.pop(identifier,None)
    monkeypatch.setattr(service,'_execute',execute)
    service.start()
    pool,owner=service.dispatch_pool,service.lease
    service.queue.put('child')
    assert entered.wait(5)
    assert capacity.snapshot()['active_count']==1
    service.close()
    assert children[0].returncode==-signal.SIGKILL
    assert not service.processes and not pool.workers and not pool.thread.is_alive()
    assert service.thread is None and service.lease is None and owner.closed
    assert capacity.snapshot()['active_count']==0
    with (service.root/'worker.lock').open('a') as contender:
        fcntl.flock(contender,fcntl.LOCK_EX|fcntl.LOCK_NB)
