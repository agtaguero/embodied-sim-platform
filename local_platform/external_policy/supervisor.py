"""Survive host death, reclaim one worker tree, then publish a cleanup receipt."""
import argparse
import ctypes
import fcntl
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

from local_platform.native.environment import allowed_environment
from .processes import RECEIPT_SCHEMA, WorkerTree, unreaped_exit
from .protocol import read_private, write_private


def run(config_path, lifetime_fd, lock_fd):
    # Deliberately no parent-death signal: EOF on the host's sole write end
    # starts cleanup even when native worker code cannot handle Python signals.
    if sys.platform != 'linux' or ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError('External supervisor requires Linux child subreaping')
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    config_path = Path(config_path)
    config = read_private(config_path)
    identity = config['identity']
    prefix = config_path.parent / identity['session_id']
    lock_path = Path(str(prefix) + '.supervisor.lock')
    inherited, expected = os.fstat(lock_fd), lock_path.stat()
    if (inherited.st_dev, inherited.st_ino) != (expected.st_dev, expected.st_ino):
        raise RuntimeError('Supervisor inherited a different session lock')
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    stopped = [False]
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.__setitem__(0, True))
    tree = WorkerTree()
    ready_path = Path(str(prefix) + '.ready.json')
    worker_ready = Path(str(prefix) + '.worker-ready.json')
    worker_config = Path(str(prefix) + '.worker-config.json')
    try:
        # The host durably changes prepared -> start_authorized before writing
        # this byte. EOF without it proves no adapter was allowed to start.
        while not stopped[0]:
            if select.select([lifetime_fd], [], [], .05)[0]:
                authorized = os.read(lifetime_fd, 1) == b'1'
                break
        else:
            authorized = False
        if authorized and not select.select([lifetime_fd], [], [], 0)[0] and not stopped[0]:
            worker = {**config['worker'], 'parent_pid': os.getpid()}
            write_private(worker_config, worker)
            environment = allowed_environment()
            environment.update({name: os.environ[name] for name in config['pass_env']})
            environment.pop(config['auth_env'], None)
            command = [config['worker_python'], '-u', '-m', 'local_platform.external_policy.worker',
                       '--config', str(worker_config), '--ready-file', str(worker_ready)]
            tree.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=environment, cwd=config['working_directory'],
                start_new_session=True, close_fds=True)
            tree.group_killed = False
            published = False
            while not stopped[0]:
                if select.select([lifetime_fd], [], [], .05)[0]:
                    break
                if unreaped_exit(tree.process) is not None:
                    break
                if not published and worker_ready.exists():
                    ready = read_private(worker_ready)
                    if ready.get('pid') != tree.process.pid:
                        raise RuntimeError('Worker readiness has a different process identity')
                    write_private(ready_path, {**ready, 'supervisor_pid': os.getpid(), 'supervision': identity})
                    published = True
    finally:
        # Retrying cleanup/storage is reconciliation, never replay of adapter
        # work. Retain the lock and parenthood until ECHILD and durable receipt.
        while True:
            try:
                tree.close()
                write_private(Path(str(prefix) + '.cleanup.json'),
                    {'schema': RECEIPT_SCHEMA, 'identity': identity, 'cleanup_complete': True})
                break
            except (OSError, RuntimeError, ValueError):
                time.sleep(.2)
        os.close(lifetime_fd)
        os.close(lock_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--lifetime-fd', required=True, type=int)
    parser.add_argument('--lock-fd', required=True, type=int)
    args = parser.parse_args()
    run(args.config, args.lifetime_fd, args.lock_fd)


if __name__ == '__main__':
    main()
