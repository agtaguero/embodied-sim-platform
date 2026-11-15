"""Execution lease acquisition and fenced process cleanup."""

class ThreadExecutionLease:
    """Compatibility for isolated callers that explicitly provide a thread lock.

    The real Manager always supplies ExecutionCapacity; a failed capacity claim
    must never fall back to this process-local lock.
    """
    pass_fds = ()

    def __init__(self, lock):
        self.lock = lock
        self.released = False

    def assert_current(self):
        if self.released:
            raise RuntimeError("Execution lease has already been released")

    def release(self, outcome):
        if not self.released:
            self.released = True
            self.lock.release()


def claim_execution_lease(capacity, scope, identifier, cancel):
    if hasattr(capacity, "claim"):
        return capacity.claim(scope, identifier, mode="exclusive", cancel=cancel)
    while not cancel():
        if capacity.acquire(timeout=.25):
            lease = ThreadExecutionLease(capacity)
            if cancel():
                lease.release("cancelled")
                return None
            return lease
    return None


def execution_pass_fds(capacity, lease):
    return tuple(dict.fromkeys((*getattr(capacity, "owner_pass_fds", ()), *lease.pass_fds)))


def reap_execution(models, processes, pending, identifier, process, lease, outcome):
    """Keep a retryable lease when descendant termination is unproven."""
    try:
        if process is not None:
            models.terminate(process)
            if process.stdout:
                process.stdout.close()
    except Exception:
        with models.lock:
            pending[identifier] = (process, lease, outcome)
        raise
    try:
        lease.release(outcome)
    except Exception:
        # The leader may be gone while an inherited child still holds the
        # lease, or this owner may have lost its fence. Keep the unreleased
        # attempt for recovery; never treat a failed release as free capacity.
        with models.lock:
            if process is not None:
                processes[identifier] = process
            pending[identifier] = (process, lease, outcome)
        raise
    with models.lock:
        processes.pop(identifier, None)
        pending.pop(identifier, None)
