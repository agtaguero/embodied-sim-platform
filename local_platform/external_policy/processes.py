"""Single-session Linux child ownership and durable supervisor receipts."""
import os
from pathlib import Path
import signal
import time

from local_platform.native.processes import process_identity

SUPERVISION_SCHEMA = 'external-policy-supervision.v1'
RECEIPT_SCHEMA = 'external-policy-cleanup.v1'


def cleanup_binding(record):
    supervision = record.get('supervision', {})
    if (supervision.get('schema') != SUPERVISION_SCHEMA
            or supervision.get('phase') not in {'prepared', 'start_authorized'}
            or not isinstance(supervision.get('nonce'), str) or len(supervision['nonce']) != 32):
        raise ValueError('Session has no supported durable supervisor identity')
    return {'session_id': record['id'], 'host_epoch': record['host_epoch'],
            'request_sha256': record['request_sha256'], 'nonce': supervision['nonce']}


def unreaped_exit(process):
    """Observe only: poll()/wait() would release authority over the worker PGID."""
    if process.returncode is not None:
        raise RuntimeError('External worker was reaped before its group was reclaimed')
    result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    if result is None:
        return None
    return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status


class WorkerTree:
    """One single-threaded subreaper owns only this worker and its descendants.

    After the final group kill, only still-owned child PIDs may be signalled.
    ECHILD, not /proc process state, proves all threads and descendants exited.
    """
    def __init__(self, process=None):
        self.process = process
        self.group_killed = process is None

    def close(self, *, timeout=2):
        if not self.group_killed:
            process = self.process
            unreaped_exit(process)
            identity = process_identity(process.pid)
            if identity['pid'] != identity['pgrp'] or identity['pid'] != identity['session']:
                raise RuntimeError('External worker does not own its process session')
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                except ProcessLookupError:
                    pass
                if sig == signal.SIGTERM:
                    deadline = time.monotonic() + 1
                    while unreaped_exit(process) is None and time.monotonic() < deadline:
                        time.sleep(.02)
            self.group_killed = True
        deadline = time.monotonic() + timeout
        while True:
            # This supervisor has one thread and no unrelated children. Until
            # this thread calls waitpid, each child PID is pinned by parenthood.
            path = Path(f'/proc/self/task/{os.getpid()}/children')
            for value in path.read_text().split():
                pid = int(value)
                exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                if exited is None:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            while True:
                try:
                    pid, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    return
                if not pid:
                    break
                if self.process is not None and pid == self.process.pid:
                    self.process.returncode = os.waitstatus_to_exitcode(status)
            if time.monotonic() >= deadline:
                raise TimeoutError('External worker descendants have not confirmed exit')
            time.sleep(.02)
