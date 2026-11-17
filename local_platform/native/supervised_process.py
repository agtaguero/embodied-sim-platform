"""Popen-compatible ownership of a worker tree through a dedicated subreaper."""
import os
import json
import re
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from . import supervised_worker
from .cleanup_obligations import cleanup_receipt as cleanup_receipt, register_supervision, confirm_supervision
from .environment import allowed_environment


class SupervisedProcess(subprocess.Popen):
    """The returned PID owns a subreaper, not the native worker itself.

    Its sole lifetime writer stays in the caller. EOF requests cleanup even
    after caller SIGKILL. Never SIGKILL this owner to implement a timeout: it
    retains the allocation until every worker descendant has been waited for.
    """
    def __init__(self, command, *, receipt_path, starting=None, started=None, pass_fds=(), parent_pid_env=None,
                 discard_receipt=False, **options):
        if not command or any(not isinstance(value, str) or not value for value in command):
            raise ValueError('Supervised execution requires an explicit argument vector')
        path = Path(receipt_path)
        if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent or path.exists():
            raise ValueError('Native cleanup receipt requires a fresh canonical path')
        if options.get('start_new_session', True) is not True or options.get('close_fds', True) is not True:
            raise ValueError('A supervised worker requires its own session and explicit inherited descriptors')
        if parent_pid_env is not None and (not isinstance(parent_pid_env, str)
                or re.fullmatch(r'SIM_PLATFORM_[A-Z_]+_PARENT_PID', parent_pid_env) is None):
            raise ValueError('Worker parent binding requires an explicit platform parent-PID variable')
        options.update(start_new_session=True, close_fds=True)
        # The caller's explicit environment is already its execution contract.
        # Without one, inherit only the platform allowlist, never ambient secrets.
        environment = options.get('env')
        options['env'] = allowed_environment() if environment is None else dict(environment)
        self.supervision = {'receipt': str(path), 'nonce': uuid.uuid4().hex}
        # Callers that write receipts into a shared, long-lived directory opt in.
        self._discard_receipt = discard_receipt
        self._obligations, self._cleanup_confirmed = [], False
        self._confirmation_lock = threading.Lock()
        self._lifetime_lock = threading.Lock()
        read_fd, self._lifetime_fd = os.pipe()
        spawned = False
        try:
            info = os.fstat(read_fd)
            if starting:
                starting({'device': info.st_dev, 'inode': info.st_ino, 'supervision': self.supervision})
            argv = [sys.executable, '-u', str(Path(supervised_worker.__file__).resolve()),
                    '--lifetime-fd', str(read_fd), '--receipt', str(path), '--nonce', self.supervision['nonce']]
            for fd in pass_fds:
                argv.extend(['--pass-fd', str(fd)])
            for name in options['env']:
                argv.extend(['--pass-env', name])
            if parent_pid_env is not None:
                argv.extend(['--parent-pid-env', parent_pid_env])
            argv.extend(['--', *command])
            super().__init__(argv, pass_fds=tuple(dict.fromkeys((*pass_fds, read_fd))), **options)
            spawned = True
            if started:
                started(self)
            register_supervision(pass_fds, self.supervision, self.pid, self._obligations)
            os.write(self._lifetime_fd, b'1')
        except BaseException as failure:
            self.request_stop()
            if spawned:
                try:
                    self.wait(timeout=10)
                except BaseException:
                    # Report the startup cause; the unconfirmed cleanup stays
                    # attached as its context and the lease still needs a receipt.
                    raise failure
            raise
        finally:
            os.close(read_fd)

    def request_stop(self):
        with self._lifetime_lock:
            if self._lifetime_fd is not None:
                os.close(self._lifetime_fd)
                self._lifetime_fd = None

    def poll(self):
        result = super().poll()
        if result is not None:
            self.request_stop()
        return result

    def wait(self, timeout=None):
        result = super().wait(timeout=timeout)
        self.request_stop()
        with self._confirmation_lock:
            if not self._cleanup_confirmed:
                receipt = cleanup_receipt(self.supervision, self.pid)
                if receipt['returncode'] != result:
                    raise RuntimeError('Native supervisor exit differs from its cleanup receipt')
                confirm_supervision(self._obligations, receipt)
                self._cleanup_confirmed = True
                if self._discard_receipt:
                    # Every lease journal now stores this receipt as its evidence,
                    # so release and recovery never read these files again.
                    for name in (self.supervision['receipt'], self.supervision['receipt'] + '.worker.json'):
                        Path(name).unlink(missing_ok=True)
        return result

    def stop_and_reap(self, timeout=10):
        self.request_stop()
        return self.wait(timeout=timeout)

    @property
    def worker_pid(self):
        """The native PID is durably recorded before its startup gate opens."""
        path = Path(self.supervision['receipt'] + '.worker.json')
        with path.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise RuntimeError('Native worker identity exceeds its budget')
        value = json.loads(raw)
        if value.get('nonce') != self.supervision['nonce'] or value.get('supervisor_pid') != self.pid:
            raise RuntimeError('Native worker identity differs from its supervisor')
        identity = value['identity']
        if type(identity['pid']) is not int or identity['pid'] != identity['pgrp'] or identity['pid'] != identity['session']:
            raise RuntimeError('Native worker identity does not own its session')
        return identity['pid']

    def __del__(self):
        if hasattr(self, '_lifetime_lock'):
            self.request_stop()
        super().__del__()
