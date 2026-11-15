"""Dispatcher shutdown must retain its real lock until the thread has exited."""
import fcntl
import queue
import threading

import pytest

from local_platform.data_assets.acquisition import OfficialAcquisitionService
from local_platform.data_assets.composition import DatasetCompositionService


class ThreadState:
    def __init__(self, *, finish_after=None):
        self.alive = True
        self.finish_after = finish_after
        self.joins = []

    def join(self, timeout):
        self.joins.append(timeout)
        if self.finish_after is not None and len(self.joins) >= self.finish_after:
            self.alive = False

    def is_alive(self):
        return self.alive


class ProcessState:
    def __init__(self):
        self.terminations = self.kills = self.waits = 0

    def terminate(self):
        self.terminations += 1

    def kill(self):
        self.kills += 1

    def wait(self):
        self.waits += 1


@pytest.fixture(params=[DatasetCompositionService, OfficialAcquisitionService])
def dispatcher(request, tmp_path):
    kind = request.param
    # Isolate the shutdown boundary from databases, downloads and publication.
    # The lease itself is real, so retained ownership is externally observable.
    service = kind.__new__(kind)
    service.stop, service.queue = threading.Event(), queue.Queue()
    service.thread = ThreadState()
    lease = (tmp_path / "worker.lock").open("a")
    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    service.lease = lease
    process = ProcessState()
    service.process = ("operation-fixture", process) if kind is OfficialAcquisitionService else process
    try:
        yield service, process, lease, tmp_path / "worker.lock"
    finally:
        if service.thread is not None:
            service.thread.alive = False
        service.close()
        if not lease.closed:
            lease.close()


def test_timed_out_close_retains_thread_and_exclusive_lease_until_retry(dispatcher):
    service, process, lease, path = dispatcher
    thread, child = service.thread, service.process
    with pytest.raises(RuntimeError, match="did not stop; worker lease remains held"):
        service.close()
    assert service.stop.is_set()
    assert service.thread is thread and service.process is child
    assert service.lease is lease and not lease.closed
    assert process.terminations == 1
    if isinstance(service, OfficialAcquisitionService):
        assert thread.joins == [10, 5]
        assert process.kills == process.waits == 1
    else:
        assert thread.joins == [125]
        assert process.kills == process.waits == 0
    with path.open("a") as contender:
        with pytest.raises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        thread.alive = False
        service.close()
        assert service.thread is None and service.lease is None and lease.closed
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_successful_shutdown_clears_thread_and_releases_lease(dispatcher):
    service, process, lease, path = dispatcher
    thread = service.thread
    thread.finish_after = 1
    service.close()
    assert service.thread is None and service.lease is None and lease.closed
    assert process.terminations == 1 and process.kills == process.waits == 0
    assert len(thread.joins) == 1
    with path.open("a") as contender:
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    service.close()  # Closing an already stopped dispatcher remains safe.


def test_official_acquisition_can_stop_after_escalation_before_releasing_lease(tmp_path):
    service = OfficialAcquisitionService.__new__(OfficialAcquisitionService)
    service.stop, service.queue = threading.Event(), queue.Queue()
    thread = service.thread = ThreadState(finish_after=2)
    process = ProcessState()
    service.process = ("operation-fixture", process)
    with (tmp_path / "worker.lock").open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        service.lease = lease
        service.close()
        assert thread.joins == [10, 5]
        assert process.terminations == process.kills == process.waits == 1
        assert service.thread is None and service.lease is None and lease.closed
