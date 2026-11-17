"""Keep a leased worker's PID reserved until its complete session group exits."""
import os
import signal
import time

from local_platform.native.processes import _live_group, process_identity


def unreaped_exit(process):
    """Observe only: poll()/wait() would release authority over the worker PGID."""
    if process.returncode is not None:
        raise RuntimeError('External worker was reaped before its group was reclaimed')
    result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    if result is None:
        return None
    return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status


def reap_worker_group(process):
    """Caller serializes observation and cleanup; failures retain the child PID.

    The unreaped direct child pins its PID/PGID even if the leader has exited.
    The shared native group-state readback must report no live members before
    wait() reaps the leader and a release receipt can be returned.
    """
    unreaped_exit(process)  # Refuse an externally reaped/reused PID before signalling.
    identity = process_identity(process.pid)
    if identity['pid'] != identity['pgrp'] or identity['pid'] != identity['session']:
        raise RuntimeError('External worker does not own its process session')
    def signal_group(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass  # Readback still has to prove the group stopped.

    signal_group(signal.SIGTERM)
    deadline = time.monotonic() + 1
    while _live_group(identity) and time.monotonic() < deadline:
        time.sleep(.02)
    # A /proc traversal can miss a helper forked while an earlier member exits.
    # TERM readback is only a grace period. Always kill the still-pinned group
    # before the final readback and before releasing its leader's PID.
    signal_group(signal.SIGKILL)
    deadline = time.monotonic() + 2
    while _live_group(identity):
        if time.monotonic() >= deadline:
            raise RuntimeError('External worker group is still active; session cleanup is pending')
        time.sleep(.02)
    process.wait(timeout=2)
