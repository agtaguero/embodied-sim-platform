"""Supervise a native evaluator and its independent continuous socket policy."""
import json
from pathlib import Path
import tempfile
import time

from local_platform.native.processes import OwnedProcesses
from local_platform.native.environment import allowed_environment


class NativeProcessError(RuntimeError):
    pass


def execute(spec, *, prepare_workspace, collect, wall_seconds=3600, startup_seconds=600, log_bytes=8 * 1024**2,
            cancelled=lambda: False, phase=lambda value: None, lease_fds=(), ownership=None, runtime_environment=None, simulator=None):
    for name, value in (("wall_seconds", wall_seconds), ("startup_seconds", startup_seconds), ("log_bytes", log_bytes)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    # Linux Unix sockets have a 108-byte path limit; deeply nested run paths do not fit.
    ipc = simulator.socket_directory if simulator else None
    with tempfile.TemporaryDirectory(prefix="sim-native-", dir=ipc) as socket_directory:
        socket_path = Path(socket_directory) / "policy.sock"
        spec = prepare_workspace(spec, socket_path)
        output = Path(spec["cwd"])
        logs = {name: output / f"{name}.log" for name in ("policy", "native")}
        owner = OwnedProcesses(output / "processes.json", context=ownership)
        environment = {**allowed_environment(), **spec.get('environment', {}),
                       "PYTHONPATH": spec["project"], "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", **(runtime_environment or {})}
        environment.pop('PYTHONHOME', None)
        environment.pop('PYTHONUSERBASE', None)
        deadline = time.monotonic() + wall_seconds
        policy = engine = None
        failure = None

        def check():
            if cancelled():
                raise InterruptedError("Native evaluation cancelled")
            if time.monotonic() >= deadline:
                raise TimeoutError("Native invocation wall budget exhausted")
            if sum(path.stat().st_size for path in logs.values()) > log_bytes:
                raise NativeProcessError("Native invocation log budget exhausted")

        try:
            with logs["policy"].open("xb") as policy_log, logs["native"].open("xb") as native_log:
                try:
                    phase("loading_policy")
                    check()
                    policy_log.write(b"Starting checkpoint policy process.\n")
                    policy_log.flush()
                    policy = owner.start(spec["policy_argv"], cwd=output, env=environment,
                                         stdout=policy_log, pass_fds=lease_fds)
                    ready_path = output / "policy-ready.json"
                    ready_deadline = min(deadline, time.monotonic() + startup_seconds)
                    while True:
                        check()
                        if policy.poll() is not None:
                            raise NativeProcessError(f"Policy exited before readiness (exit {policy.returncode})")
                        if ready_path.exists():
                            ready = json.loads(ready_path.read_text())
                            if (ready.get("schema") != "native-policy-ready.v1" or ready.get("pid") != policy.worker_pid
                                    or ready.get("identity") != spec["policy_identity"]
                                    or ready.get("socket") != str(socket_path) or not socket_path.is_socket()):
                                raise NativeProcessError("Policy readiness differs from the owned invocation")
                            break
                        if time.monotonic() >= ready_deadline:
                            raise TimeoutError("Native policy startup budget exhausted")
                        time.sleep(.1)
                    policy_log.write(b"Checkpoint policy ready for native observations.\n")
                    policy_log.flush()
                    phase("evaluating")
                    check()
                    if simulator:
                        engine = simulator.start(spec, socket_path)
                    else:
                        engine = owner.start(spec["argv"], cwd=output, env=environment,
                                             stdout=native_log, pass_fds=lease_fds)
                    # The policy may exit normally after the evaluator closes its final RPC.
                    # Wait for both processes; any nonzero policy exit is an execution failure.
                    while engine.poll() is None or policy.poll() is None:
                        check()
                        if policy.poll() not in (None, 0):
                            raise NativeProcessError(f"Policy execution failed (exit {policy.returncode})")
                        if engine.poll() not in (None, 0):
                            raise NativeProcessError(f"Native evaluator failed (exit {engine.returncode})")
                        time.sleep(.1)
                    check()
                    if policy.returncode != 0 or engine.returncode != 0:
                        raise NativeProcessError(f"Native processes failed (policy={policy.returncode}, evaluator={engine.returncode})")
                except (OSError, EOFError, RuntimeError) as exc:
                    failure = exc
        finally:
            try:
                phase("cleaning_up")
            finally:
                try:
                    if engine is not None and simulator:
                        try:
                            simulator.finish()
                        except (OSError, EOFError, RuntimeError, ValueError) as error:
                            failure = failure or error
                finally:
                    owner.close()  # A failed reap keeps the capacity lease held.
        result = {"status": "cancelled" if isinstance(failure, InterruptedError) else "failed",
                  "cases": [], "metrics": {}, "requested_cases": spec["configuration"]["episodes"],
                  "completed_cases": 0, "execution_errors": 0 if isinstance(failure, InterruptedError) else 1,
                  "video_decode_verified": False, "official_score_comparable": False}
        if failure is None:
            try:
                result = collect(spec, exit_code=engine.returncode)
            except (OSError, ValueError, KeyError) as exc:
                failure = exc
        result.update(cleanup_complete=True, phase="finished", stop_reason=str(failure) if failure else None,
                      policy_returncode=policy.returncode if policy is not None else None,
                      native_returncode=engine.returncode if engine is not None else None,
                      logs={name: {"path": str(path), "size_bytes": path.stat().st_size} for name, path in logs.items()})
        phase("finished")
        return result
