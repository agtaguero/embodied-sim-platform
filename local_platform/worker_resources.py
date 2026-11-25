"""Explicit CPU admission for service-owned subprocesses.

The caller keeps this context through process reclamation and publication.
Children inherit both the control-plane and attempt locks.
"""
from contextlib import contextmanager, nullcontext
import logging
import os
import queue as queue_module
import signal
import threading
import time

from local_platform.execution_capacity.configuration import dispatch_workers

# A finished worker frees a dispatch slot: re-evaluate pending work at once.
_WAKE = object()
# Capacity configuration or device changes have no event; re-check this often.
_RECHECK_SECONDS = 1.0
_MAX_DEFERRED_RETRY_SECONDS = 60.0


def reap_process(process):
    """Reap a service-created process session before returning its allocation."""
    from local_platform.native.supervised_process import SupervisedProcess
    if isinstance(process, SupervisedProcess):
        process.stop_and_reap()
        return
    for sig, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            process.wait(timeout=5)
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                process.wait(timeout=5)
                return
            time.sleep(.05)
    raise RuntimeError("CPU worker process group has not exited; its resource lease remains held")


@contextmanager
def cpu_lease(capacity, scope, identifier, *, cancel=None, pending=None):
    if capacity is None:
        raise RuntimeError("Worker execution requires the application's resource pool")
    if getattr(capacity, 'cluster_execution', None) is not None:
        from local_platform.cluster_execution.runner import RemoteCoordinationLease
        lease = RemoteCoordinationLease(capacity, scope, identifier, cancel)
    else:
        lease = capacity.claim(scope, identifier, mode="cpu_shared", cancel=cancel)
    if lease is None:
        raise RuntimeError("CPU execution cancelled or resource pool is stopping")
    try:
        with lease:
            yield lease
    except BaseException as exc:
        from local_platform.persistence.business_queue import ControllerDetached
        if isinstance(exc, ControllerDetached):
            raise
        # Only exception exits enter this collection. The service must reap
        # its process tree before retrying release during close; it must never
        # release a still-active request merely because shutdown has begun.
        if pending is not None:
            pending[lease.id] = lease
        raise


def remote_dispatch_limit(cluster):
    configured = cluster.executor.configuration.dispatch_workers
    # This bounds controller supervisor threads, not cluster compute capacity.
    # Kubernetes admits each Pod from its complete, trusted profile.
    return configured if configured is not None else dispatch_workers()


class DispatchPool:
    """Bound CPU/GPU dispatcher groups; leases bound their shared execution.

    The dispatcher sleeps on its queue: new items and finished workers wake it,
    and a periodic recheck covers capacity changes.
    """

    def __init__(self, queue, execute, capacity, stop, name, *, resource_mode="cpu_shared", workload="service", business_lane=None):
        self.queue, self.execute, self.capacity, self.stop = queue, execute, capacity, stop
        self.name = name
        self.resource_mode = resource_mode
        self.workload = workload  # Must match the workload its execute() claims with.
        self.condition = threading.Condition()
        self.workers = set()
        self.worker_modes = {}
        self.deferred = {}
        from local_platform.persistence.business_queue import for_capacity
        self.business_queue = for_capacity(capacity) if business_lane else None
        self.business_lane = business_lane
        self.dispatch_owner = None
        target = self._dispatch_durable if self.business_queue else self._dispatch
        self.thread = threading.Thread(target=target, name=name, daemon=True)

    def start(self):
        # Reject bad deployment settings before accepting work, not after a
        # coordinator has dequeued and stranded the first task.
        cluster = getattr(self.capacity, 'cluster_execution', None)
        if cluster is not None:
            self.capacity.assert_owner()
            remote_dispatch_limit(cluster)
        else:
            dispatch_workers(self.capacity.snapshot(), self.workload)
        if self.business_queue is not None:
            self.dispatch_owner = self.business_queue.own_lane(self.business_lane)
        self.thread.start()
        return self

    def _run(self, item, work_id=None):
        from local_platform.persistence.business_queue import ControllerDetached, executing
        try:
            with executing(work_id, self.dispatch_owner) if work_id is not None else nullcontext():
                self.execute(item)
        except ControllerDetached:
            return
        except Exception:
            logging.getLogger(__name__).exception("%s worker failed: %s", self.name, item)
        finally:
            with self.condition:
                self.workers.discard(threading.current_thread())
                self.worker_modes.pop(threading.current_thread(), None)
                self.condition.notify_all()
            self.queue.put(_WAKE)

    def defer_publication(self, item, delay, still_current):
        from local_platform.persistence.business_queue import current_work
        with self.condition:
            self.deferred[item] = (time.monotonic() + delay, current_work(), still_current, max(delay, _RECHECK_SECONDS))
        self.queue.put(_WAKE)

    def _resume_publications(self):
        now = time.monotonic()
        with self.condition:
            due = [(item, retry) for item, retry in self.deferred.items() if retry[0] <= now]
        for item, retry in due:
            _, work_id, still_current, delay = retry
            try:
                if self.business_queue is not None:
                    self.business_queue.retry_claim(self.business_lane, work_id, self.dispatch_owner)
                elif still_current():
                    self.queue.put(item)
            except Exception:
                logging.getLogger(__name__).exception("%s could not resume publication for %s", self.name, item)
                with self.condition:
                    if self.deferred.get(item) is retry:
                        delay = min(2 * delay, _MAX_DEFERRED_RETRY_SECONDS)
                        self.deferred[item] = (time.monotonic() + delay, work_id, still_current, delay)
                continue
            with self.condition:
                if self.deferred.get(item) is retry:
                    del self.deferred[item]

    def _dispatch_durable(self):
        # Notifications are hints. A committed row remains discoverable after a
        # process exit or a missed wakeup, including work submitted on another API.
        limit = remote_dispatch_limit(self.capacity.cluster_execution)
        while not self.stop.is_set():
            try:
                self.capacity.assert_owner()
                self._resume_publications()
                with self.condition:
                    while len(self.workers) < limit and not self.stop.is_set():
                        item = self.business_queue.claim(self.business_lane, self.dispatch_owner)
                        if item is None:
                            break
                        worker = threading.Thread(target=self._run, args=(item["source_id"], item["id"]),
                                                  name=self.name + "-task", daemon=True)
                        self.workers.add(worker)
                        worker.start()
            except Exception:
                logging.getLogger(__name__).exception("%s could not claim durable work", self.name)
            try:
                item = self.queue.get(timeout=_RECHECK_SECONDS)
                while item is not None:
                    item = self.queue.get_nowait()
                return
            except queue_module.Empty:
                pass

    def _dispatch(self):
        pending = []
        while not self.stop.is_set():
            try:
                self._resume_publications()
                with self.condition:
                    waiting = bool(self.deferred)
                item = self.queue.get(timeout=_RECHECK_SECONDS if pending or waiting else None)
                while True:
                    if item is None:
                        return
                    if item is not _WAKE:
                        pending.append(item)
                    item = self.queue.get_nowait()
            except queue_module.Empty:
                pass
            if not pending:
                continue
            try:
                cluster = getattr(self.capacity, 'cluster_execution', None)
                if cluster is not None:
                    self.capacity.assert_owner()
                    snapshot, limit = {}, remote_dispatch_limit(cluster)
                else:
                    snapshot = self.capacity.snapshot()
                    # An unavailable local owner cannot dispatch local workers.
                    limit = dispatch_workers(snapshot, self.workload) if snapshot.get("cpu_slots") is not None else 0
            except Exception:
                logging.getLogger(__name__).exception("%s could not read the resource pool", self.name)
                continue
            gpu_limit = limit if cluster is not None else min(limit, max(1, len(snapshot.get("gpu_devices", ())))) if limit else 0
            with self.condition:
                if self.stop.is_set():
                    return
                for item in tuple(pending):
                    try:
                        mode = self.resource_mode(item) if callable(self.resource_mode) else self.resource_mode
                    except Exception:
                        # The execution handler owns validation and durable
                        # failure reporting. It will reject this malformed job.
                        mode = "invalid"
                    gpu_workers = sum(value == "gpu" for value in self.worker_modes.values())
                    # GPU requests can wait on memory screening or unavailable
                    # devices without reserving any CPU. Keep CPU dispatchers
                    # independent so those waiters cannot hide runnable work
                    # from the resource pool's oldest-satisfiable admission.
                    if ((cluster is not None and len(self.workers) >= limit) or
                            (cluster is None and ((mode == "gpu" and gpu_workers >= gpu_limit) or
                             (mode != "gpu" and len(self.workers) - gpu_workers >= limit)))):
                        continue
                    pending.remove(item)
                    worker = threading.Thread(target=self._run, args=(item,), name=self.name + "-task", daemon=True)
                    self.workers.add(worker)
                    self.worker_modes[worker] = mode
                    worker.start()

    def close(self, timeout=15):
        self.stop.set()
        self.queue.put(None)
        with self.condition:
            self.condition.notify_all()
        deadline = time.monotonic() + timeout
        if self.thread.ident is not None:
            self.thread.join(timeout=max(0, deadline - time.monotonic()))
        with self.condition:
            workers = tuple(self.workers)
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
        if self.thread.is_alive() or any(worker.is_alive() for worker in workers):
            raise RuntimeError(self.name + " still has active workers; resource ownership must be retained")
        if self.dispatch_owner is not None:
            self.business_queue.release_lane(self.business_lane)
            self.dispatch_owner = None
