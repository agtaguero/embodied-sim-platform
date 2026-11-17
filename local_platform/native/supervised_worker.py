"""Keep allocation FDs until a native command and every descendant are reaped."""
import argparse
import ctypes
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
import traceback

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from local_platform.native.process_tree import WorkerTree, unreaped_exit
from local_platform.native.processes import process_identity
from local_platform.native.environment import allowed_environment
from local_platform.native.serde import atomic_private_json


def write_private(path, value):
    atomic_private_json(path, value)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def run(command, lifetime_fd, receipt, nonce, pass_fds, parent_pid_env=None, pass_env=()):
    if sys.platform != 'linux' or ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError('Native worker ownership requires Linux child subreaping')
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    stopped = [False]
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.__setitem__(0, True))
    tree = WorkerTree()
    code = -signal.SIGTERM
    failed = False
    try:
        while not stopped[0]:
            if select.select([lifetime_fd], [], [], .05)[0]:
                authorized = os.read(lifetime_fd, 1) == b'1'
                break
        else:
            authorized = False
        if authorized and not stopped[0] and not select.select([lifetime_fd], [], [], 0)[0]:
            gate_read, gate_write = os.pipe()
            try:
                # The stdlib-only gate does not import the target's packages.
                # Preserve frozen runtime/overlay precedence in PYTHONPATH.
                argv = [sys.executable, '-u', str(Path(__file__).with_name('processes.py')),
                    '--parent-pid', str(os.getpid()), '--startup-gate-fd', str(gate_read), '--', *command]
                environment = allowed_environment()
                environment.update({name: os.environ[name] for name in pass_env})
                if parent_pid_env is not None:
                    environment[parent_pid_env] = str(os.getpid())
                tree.process = subprocess.Popen(argv, stdin=0, stdout=1, stderr=2, env=environment,
                    start_new_session=True, close_fds=True, pass_fds=tuple((*pass_fds, gate_read)))
                tree.group_killed = False
                write_private(Path(receipt + '.worker.json'), {'nonce': nonce, 'supervisor_pid': os.getpid(),
                    'identity': process_identity(tree.process.pid)})
                os.write(gate_write, b'1')
            finally:
                os.close(gate_read)
                os.close(gate_write)
            while not stopped[0]:
                if select.select([lifetime_fd], [], [], .05)[0]:
                    break
                result = unreaped_exit(tree.process)
                if result is not None:
                    code = result
                    break
    except Exception:
        traceback.print_exc()
        failed, code = True, 1
    finally:
        while True:
            try:
                tree.close()
                if tree.process is not None and not failed:
                    code = tree.process.returncode
                write_private(Path(receipt), {'schema': 'native-process-cleanup.v1', 'nonce': nonce,
                    'supervisor_pid': os.getpid(), 'cleanup_complete': True, 'returncode': code})
                break
            except (OSError, RuntimeError, ValueError):
                # Reconcile termination only, never replay the native command.
                # Keeping this process alive also retains all allocation FDs.
                time.sleep(.2)
        os.close(lifetime_fd)
    if code < 0:
        if -code != signal.SIGKILL:
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lifetime-fd', required=True, type=int)
    parser.add_argument('--receipt', required=True)
    parser.add_argument('--nonce', required=True)
    parser.add_argument('--pass-fd', action='append', type=int, default=[])
    parser.add_argument('--parent-pid-env')
    parser.add_argument('--pass-env', action='append', default=[])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('A native command is required')
    return run(command, args.lifetime_fd, args.receipt, args.nonce, args.pass_fd, args.parent_pid_env, args.pass_env)


if __name__ == '__main__':
    raise SystemExit(main())
