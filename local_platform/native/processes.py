"""Linux process ownership shared by benchmark and policy supervisors.

No simulator/model imports. Persist a startup gate before fork, then record the
child's boot/PID/start/session identity before allowing it to execute native code.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def _read_registry(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Owned process registry must be a canonical regular file")
    with path.open("rb") as stream:
        raw = stream.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError("Owned process registry exceeds its byte budget")
    return json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def _atomic_registry(path, value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    if len(raw) > 64 * 1024:
        raise ValueError("Owned process registry exceeds its byte budget")
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def process_identity(pid):
    """Linux identity stable across PID reuse; no command-line trust required."""
    raw = Path(f"/proc/{pid}/stat").read_text()
    fields = raw[raw.rfind(")") + 2:].split()
    return {"pid": pid, "pgrp": int(fields[2]), "session": int(fields[3]),
            "start_ticks": int(fields[19]),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}


def bind_parent_lifetime(expected_parent):
    """Called before a child may import GPU libraries or open a model."""
    if sys.platform != "linux" or type(expected_parent) is not int or expected_parent <= 1:
        raise RuntimeError("A live Linux supervisor is required")
    import ctypes
    if (os.getppid() != expected_parent or
            ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or
            os.getppid() != expected_parent):
        raise RuntimeError("Model supervisor exited before lifetime binding")


def await_startup_gate(fd, expected_parent):
    bind_parent_lifetime(expected_parent)
    try:
        # The supervisor opens the gate only after syncing the child's identity.
        # The owning task enforces its deadline. EOF cancels startup and parent
        # death terminates this process even while the registration is pending.
        if os.read(fd, 1) != b"1":
            raise RuntimeError("Model startup was not acknowledged by its supervisor")
        if os.getppid() != expected_parent:
            raise RuntimeError("Model supervisor exited before startup acknowledgement")
    finally:
        os.close(fd)


def _live_group(identity):
    if identity["boot_id"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        return []
    try:
        current = process_identity(identity["pid"])
    except FileNotFoundError:
        current = None
    if current is not None and current != identity:
        raise RuntimeError("Recorded worker PID has been reused; refusing to signal it")
    members = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            raw = (path / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            if int(fields[2]) == identity["pgrp"] and fields[0] != "Z":
                if int(fields[3]) != identity["session"] or int(fields[19]) < identity["start_ticks"]:
                    raise RuntimeError("Worker group no longer matches its recorded process identity")
                members.append(int(path.name))
        except (FileNotFoundError, ProcessLookupError):
            pass
    return members


def reap_owned_processes(path, *, timeout=5):
    """After outer termination, reap recorded worker and model groups.

    A pending gate is persisted before fork, closing the Popen-to-registration
    crash gap. Its unique pipe inode identifies an unregistered child. The
    supervisor must first stop/reap its Popen outer process/group.
    """
    path = Path(path)
    if not path.exists():
        return {"reaped": True, "registered": False}
    registry = _read_registry(path)
    if registry.get("schema") not in {"robotwin-owned-processes.v1", "native-owned-processes.v1"}:
        raise ValueError("Invalid owned process registry")
    groups = registry["processes"]
    supervised = registry.get('supervised_processes', {})
    gates = {(item["device"], item["inode"]) for item in registry.get("pending_gates", [])}
    if gates:
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                identity = process_identity(int(process.name))
                if identity in groups:
                    continue
                for fd in (process / "fd").iterdir():
                    try:
                        stat = fd.stat()
                    except FileNotFoundError:
                        continue
                    if (stat.st_dev, stat.st_ino) in gates:
                        if identity["pid"] == identity["pgrp"] == identity["session"]:
                            groups.append(identity)
                            pending = next(item for item in registry.get('pending_gates', [])
                                           if (item['device'], item['inode']) == (stat.st_dev, stat.st_ino))
                            if pending.get('supervision'):
                                supervised[str(identity['pid'])] = pending['supervision']
                        else:
                            # A fork caught before setsid still belongs to the
                            # already-owned outer group and will be reaped there.
                            if not any(item["pgrp"] == identity["pgrp"] for item in groups):
                                raise RuntimeError("Pending child left its owned supervisor group")
                        break
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    if any(item["pid"] != item["pgrp"] or item["pgrp"] != item["session"] for item in groups):
        raise ValueError("Every registered worker must own a separate process session")
    # New supervisors retain parenthood across setsid/close_fds and attest ECHILD.
    # Never kill them: an absent PID or process group alone cannot release a lease.
    from .supervised_process import cleanup_receipt
    for identity in tuple(groups):
        binding = supervised.get(str(identity['pid']))
        if binding is None:
            continue  # Historical native/policy transport groups retain their old contract.
        try:
            cleanup_receipt(binding, identity['pid'])
        except FileNotFoundError:
            if _live_group(identity):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(identity['pid'], signal.SIGTERM)
            deadline = time.monotonic() + timeout
            while True:
                try:
                    cleanup_receipt(binding, identity['pid'])
                    break
                except FileNotFoundError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Native supervisor has no cleanup receipt; capacity remains reserved')
                    time.sleep(.02)
        deadline = time.monotonic() + timeout
        while _live_group(identity):
            if time.monotonic() >= deadline:
                raise RuntimeError('Native supervisor still retains its allocation')
            time.sleep(.02)
        groups.remove(identity)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for identity in groups:
            if _live_group(identity):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(identity["pgrp"], sig)
        deadline = time.monotonic() + min(timeout, 1 if sig == signal.SIGTERM else timeout)
        while any(_live_group(item) for item in groups) and time.monotonic() < deadline:
            time.sleep(.02)
    if any(_live_group(item) for item in groups):
        raise RuntimeError("Owned native process group still lives; capacity cannot be released")
    return {"reaped": True, "registered": True}


class OwnedProcesses:
    """Own native command sessions and their durable pre-start registration."""

    def __init__(self, path, *, context=None):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.parent.resolve(strict=True) != self.path.parent:
            raise ValueError("Process registry must have a canonical absolute parent")
        if self.path.exists():
            raise FileExistsError("Use a fresh process registry for each invocation")
        self.registry = {"schema": "native-owned-processes.v1", "worker_identity": process_identity(os.getpid()),
                         "processes": [], "pending_gates": [], "supervised_processes": {}, "context": context or {}}
        self.handles = []
        self.closed = False
        self._persist()

    def _persist(self):
        _atomic_registry(self.path, self.registry)

    def starting(self, gate):
        """Register a policy transport's gate before it forks its own session."""
        if self.closed:
            raise RuntimeError("Native process owner is closed")
        self.registry["pending_gates"].append(gate)
        self._persist()

    def started(self, identity):
        """Record the transport-owned session before releasing its startup gate."""
        if self.closed or identity["pid"] != identity["pgrp"] or identity["pid"] != identity["session"]:
            raise RuntimeError("Policy child must establish its own live session")
        self.registry["processes"].append(identity)
        if self.registry["pending_gates"]:
            self.registry["pending_gates"].pop()
        self._persist()

    def start(self, command, *, cwd, env, stdout, pass_fds=()):
        if self.closed:
            raise RuntimeError("Native process owner is closed")
        if not command or any(not isinstance(arg, str) or not arg for arg in command):
            raise ValueError("Native command must be a nonempty argument vector")
        from .supervised_process import SupervisedProcess
        import uuid

        def registered(process):
            self.handles.append(process)
            identity = process_identity(process.pid)
            if identity['pid'] != identity['pgrp'] or identity['pid'] != identity['session']:
                raise RuntimeError('Native supervisor did not establish its own session')
            self.registry['processes'].append(identity)
            self.registry['supervised_processes'][str(process.pid)] = process.supervision
            self.registry['pending_gates'].pop()
            self._persist()

        try:
            return SupervisedProcess(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=stdout, stderr=subprocess.STDOUT, pass_fds=pass_fds,
                receipt_path=self.path.with_name(self.path.name + '.' + uuid.uuid4().hex + '.cleanup.json'),
                starting=self.starting, started=registered)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.closed = True
        # Ask every supervisor to stop before waiting on any, and keep going after
        # a failure: one unconfirmed policy must not leave its evaluator running
        # or skip reconciling the registry.
        for process in self.handles:
            process.request_stop()
        errors, result = [], None
        for process in self.handles:
            try:
                process.stop_and_reap()
            except BaseException as exc:
                errors.append(exc)
        try:
            result = reap_owned_processes(self.path)
        except BaseException as exc:
            errors.append(exc)
        for process in self.handles:
            try:
                process.wait(timeout=2)
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise errors[0]
        return result

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def main():
    parser = argparse.ArgumentParser(description="Enter an acknowledged native child session")
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--startup-gate-fd", type=int, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("A native command is required")
    await_startup_gate(args.startup_gate_fd, args.parent_pid)
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
