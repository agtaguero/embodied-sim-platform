"""Supervise an unchanged native evaluator and its independent policy server."""
import os
from pathlib import Path
import time

from local_platform.native.processes import OwnedProcesses
from .contracts import integer
from .native import prepare_workspace
from .results import collect, execution_errors
from local_platform.native.environment import allowed_environment


class NativeProcessError(RuntimeError):
    pass


def listening(pid, port):
    """A LISTEN socket must belong to our policy PID, not just occupy its port.

    Upstream constructs the model before opening this socket. No observation,
    reset or inference is sent here, so readiness cannot advance the policy RNG.
    """
    sockets = set()
    try:
        descriptors = list((Path("/proc") / str(pid) / "fd").iterdir())
    except FileNotFoundError:
        return False  # The supervisor checks the child's exit on the next poll.
    for fd in descriptors:
        try:
            link = os.readlink(fd)
        except FileNotFoundError:
            continue
        if link.startswith("socket:["):
            sockets.add(link[8:-1])
    with Path("/proc/net/tcp").open() as stream:
        next(stream)
        for line in stream:
            fields = line.split()
            if fields[1] == f"0100007F:{port:04X}" and fields[3] == "0A" and fields[9] in sockets:
                return True
    return False


def execute(spec, policy_command, inventory, *, policy_port, wall_seconds,
            startup_seconds=600, log_bytes=128 * 1024**2, cancelled=lambda: False,
            phase=lambda value: None, lease_fds=(), ownership=None, runtime_environment=None, peer=None, remote=None):
    """Run one configuration/seed with one continuous native policy RNG stream.

    This is an internal execution primitive. Its caller must verify frozen
    source/assets/checkpoint/environment identities and hold the capacity lease.
    Cancellation and operational budgets never count as native task failures.
    """
    for label, value in (("wall_seconds", wall_seconds), ("startup_seconds", startup_seconds), ("log_bytes", log_bytes)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{label} must be a positive integer")
    integer(policy_port, "policy port", 1, 65535)
    output = Path(spec["cwd"])
    prepare_workspace(spec)
    logs = {name: output / f"{name}.log" for name in ("policy", "native")}
    deadline = time.monotonic() + wall_seconds
    policy = engine = None
    failure = None
    owner = OwnedProcesses(output / "processes.json", context=ownership)
    environment = {**allowed_environment(), "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                   "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", **(runtime_environment or {})}

    def check():
        if cancelled():
            raise InterruptedError("Native evaluation cancelled")
        if time.monotonic() >= deadline:
            raise TimeoutError("Native invocation wall budget exhausted")
        if sum(path.stat().st_size for path in logs.values()) > log_bytes:
            raise NativeProcessError("Native invocation log budget exhausted")
        if peer is not None and engine is not None and not peer.rpc.call("alive"):
            raise NativeProcessError("RoboDojo policy container lost its model process")
        if policy is not None and policy.poll() is not None:
            raise NativeProcessError(f"Policy server exited (code={policy.returncode})")

    try:
        with logs["policy"].open("xb") as policy_log, logs["native"].open("xb") as native_log:
            try:
                check()
                phase("loading_policy")
                check()
                if peer is not None:
                    peer.rpc.call("start", remote)
                    environment.update(SIM_PLATFORM_ROBODOJO_ACTION_EVIDENCE=str(output / "first-action.json"),
                                       SIM_PLATFORM_RUNTIME_HOME="/tmp/robodojo-home", XDG_CACHE_HOME="/tmp/cache",
                                       CUDA_CACHE_PATH="/tmp/cuda", TORCH_HOME="/tmp/torch", TRITON_CACHE_DIR="/tmp/triton")
                else:
                    policy = owner.start(policy_command, cwd=output, env=environment, stdout=policy_log, pass_fds=lease_fds)
                    ready_deadline = min(deadline, time.monotonic() + startup_seconds)
                    while True:
                        check()
                        try:
                            worker_pid = policy.worker_pid
                        except FileNotFoundError:
                            worker_pid = None
                        denied = False
                        if worker_pid is not None:
                            try:
                                if listening(worker_pid, policy_port):
                                    break
                            except PermissionError:
                                # Linux can revoke access to the dying child's descriptors
                                # before its supervisor publishes the exit status.
                                denied = True
                        if time.monotonic() >= ready_deadline:
                            if denied:
                                raise NativeProcessError("Could not verify policy socket ownership: permission denied")
                            raise TimeoutError("Native policy startup budget exhausted")
                        time.sleep(.1)
                phase("evaluating")
                check()
                engine = owner.start(spec["argv"], cwd=spec["cwd"], env=environment, stdout=native_log, pass_fds=lease_fds)
                while engine.poll() is None:
                    check()
                    time.sleep(.1)
                check()
                if engine.returncode:
                    with logs["native"].open("rb") as stream:
                        stream.seek(max(0, logs["native"].stat().st_size - 2048))
                        detail = stream.read(2048).decode("utf-8", "replace").strip()
                    raise NativeProcessError(f"Native evaluator exited (code={engine.returncode}): {detail}")
            except (OSError, EOFError, RuntimeError) as exc:
                failure = exc
    finally:
        try:
            phase("cleaning_up")
        finally:
            # Cleanup errors propagate: a failed reap must never release capacity
            # under the guise of an ordinary failed benchmark case.
            owner.close()
            if peer is not None:
                # The companion can append to policy.log until it confirms shutdown.
                peer.finish()
    errors = execution_errors(logs["native"])
    if failure is not None and not isinstance(failure, InterruptedError):
        errors["count"] += 1
        errors["examples"] = [str(failure), *errors["examples"]][:16]
    result = collect(spec, inventory, returncode=engine.returncode if engine is not None else 1, errors=errors)
    if isinstance(failure, InterruptedError):
        result["status"] = "cancelled"
    result.update(policy_returncode=policy.returncode if policy is not None else None,
                  cleanup_complete=True, phase="finished", stop_reason=str(failure) if failure else None,
                  logs={name: {"path": str(path), "size_bytes": path.stat().st_size} for name, path in logs.items()})
    evidence = output / "first-action.json"
    if peer is not None and result["status"] == "completed":
        from .contracts import read_json
        try:
            result["first_action"] = read_json(evidence)
        except (OSError, ValueError) as error:
            detail = "Missing or invalid first-action evidence: " + str(error)
            errors["count"] += 1
            errors["examples"] = [detail, *errors["examples"]][:16]
            result.update(status="execution_failed", stop_reason=detail)
    phase("finished")
    return result
