"""Execution lease acquisition and fenced process cleanup."""

def execution_pass_fds(capacity, lease):
    return tuple(dict.fromkeys((*capacity.owner_pass_fds, *lease.pass_fds)))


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
