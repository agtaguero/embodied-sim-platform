"""Supervise one original PPO invocation and retain operational failures."""
from pathlib import Path
import time

from local_platform.native.processes import OwnedProcesses
from . import visual
from .native import prepare_workspace
from .results import collect
from local_platform.native.environment import allowed_environment


def execute(spec, *, wall_seconds=3600, log_bytes=8 * 1024**2, cancelled=lambda: False,
            phase=lambda value: None, lease_fds=(), ownership=None, runtime_environment=None):
    for name, value in (("wall_seconds", wall_seconds), ("log_bytes", log_bytes)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    output = Path(spec["cwd"])
    if "visual" in spec:
        visual.prepare(spec)
    else:
        prepare_workspace(spec)
    log = output / "native.log"
    owner = OwnedProcesses(output / "processes.json", context=ownership)
    environment = {**allowed_environment(), "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                   "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    if runtime_environment:
        environment.update(runtime_environment)
    deadline, process, stop_reason, status = time.monotonic() + wall_seconds, None, None, "failed"
    offset, evaluating = 0, False
    try:
        with log.open("xb") as stream:
            phase("initializing_native")
            if cancelled():
                status, stop_reason = "cancelled", "Native evaluation cancelled before launch"
            else:
                process = owner.start(spec["argv"], cwd=spec["cwd"], env=environment,
                                      stdout=stream, pass_fds=lease_fds)
                while True:
                    if cancelled():
                        status, stop_reason = "cancelled", "Native evaluation cancelled"
                        break
                    if time.monotonic() >= deadline:
                        stop_reason = "Native invocation wall budget exhausted"
                        break
                    if log.stat().st_size > log_bytes:
                        stop_reason = "Native invocation log budget exhausted"
                        break
                    if not evaluating:
                        with log.open("rb") as reader:
                            reader.seek(max(0, offset - 32))
                            chunk = reader.read(64 * 1024)
                            offset = reader.tell()
                        if b"\nEvaluating\n" in chunk:
                            evaluating = True
                            phase("evaluating")
                    if process.poll() is not None:
                        break
                    time.sleep(.1)
    finally:
        try:
            phase("cleaning_up")
        finally:
            # Reaping errors must escape so the manager retains the capacity lease.
            owner.close()
    result = {"status": status, "cases": [], "metrics": {}, "requested_cases": spec["requested_cases"],
              "completed_cases": 0, "execution_errors": 0, "official_score_comparable": False,
              "video_decode_verified": False, "catalog_sha256": spec["catalog_sha256"]}
    if stop_reason is None or ("visual" in spec and status == "cancelled"):
        try:
            exit_code = process.returncode if process else None
            if "visual" in spec:
                result = visual.collect(spec, exit_code=exit_code, cancelled=status == "cancelled")
            else:
                result = collect(spec, log, exit_code=exit_code)
        except (OSError, ValueError, KeyError) as exc:
            stop_reason = str(exc)
    if stop_reason is not None:
        result["execution_errors"] = 0 if status == "cancelled" else 1
    result.update(cleanup_complete=True, phase="finished", stop_reason=stop_reason,
                  native_returncode=process.returncode if process is not None else None,
                  logs={"native": {"path": str(log), "size_bytes": log.stat().st_size}})
    phase("finished")
    return result
