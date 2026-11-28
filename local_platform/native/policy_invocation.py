"""Own the native serial invocation and its separately registered policy child."""
import hashlib
import json
from pathlib import Path
import time

from local_platform.native.processes import OwnedProcesses, _read_registry, reap_owned_processes
from local_platform.native.environment import process_environment


def reap_policy(output, ownership):
    path = Path(output) / "policy-processes.json"
    if path.exists():
        if _read_registry(path).get("context") != ownership:
            raise RuntimeError("Native policy ownership differs from its queued invocation")
        reap_owned_processes(path)


def execute(spec, *, benchmark, worker_module, requested_cases, collect, wall_seconds=14400, log_bytes=8 * 1024**2, cancelled=lambda: False,
            phase=lambda value: None, lease_fds=(), ownership=None, runtime_environment=None):
    output = Path(spec["cwd"])
    output.mkdir(parents=True, exist_ok=False)
    request = {key: spec[key] for key in ("configuration", "source", "model_binding_path",
                                         "model_identity", "native_identity", "ffmpeg")}
    if spec.get("paired_policy"):
        request["paired_policy"] = True
    request["ownership"] = ownership
    raw = json.dumps(request, sort_keys=True, allow_nan=False).encode()
    request_path = output / "request.json"
    request_path.write_bytes(raw)
    spec = {**spec, "request_sha256": hashlib.sha256(raw).hexdigest()}
    argv = [spec["native_python"], "-u", "-m", worker_module,
            "--request", str(request_path), "--identity", spec["request_sha256"], "--output", str(output)]
    for fd in lease_fds:
        argv.extend(("--lease-fd", str(fd)))
    environment = {**process_environment(spec["model_binding"]), **(runtime_environment or {})}
    owner = OwnedProcesses(output / "processes.json", context=ownership)
    log = output / "native.log"
    deadline = time.monotonic() + wall_seconds
    process, stop_reason, status, evaluating = None, None, "failed", False
    try:
        with log.open("xb") as stream:
            phase("loading_policy")
            if cancelled():
                status, stop_reason = "cancelled", "Native evaluation cancelled before launch"
            else:
                process = owner.start(argv, cwd=spec["project"], env=environment,
                                      stdout=stream, pass_fds=lease_fds)
                while True:
                    if cancelled():
                        status, stop_reason = "cancelled", "Native evaluation cancelled"
                        break
                    if time.monotonic() >= deadline:
                        stop_reason = "Native invocation wall budget exhausted"
                        break
                    policy_log = output / "policy.log"
                    if log.stat().st_size + (policy_log.stat().st_size if policy_log.exists() else 0) > log_bytes:
                        stop_reason = "Native invocation log budget exhausted"
                        break
                    if not evaluating and (output / "phase.json").is_file():
                        evaluating = True
                        phase("evaluating")
                    if process.poll() is not None:
                        break
                    time.sleep(.1)
    finally:
        try:
            phase("cleaning_up")
        finally:
            try:
                owner.close()
            finally:
                reap_policy(output, ownership)
    result = {"benchmark_id": benchmark, "status": status, "cases": [], "metrics": {},
              "requested_cases": requested_cases, "completed_cases": 0,
              "execution_errors": 0, "video_decode_verified": False, "official_score_comparable": False}
    if stop_reason is None:
        try:
            result = collect(spec, exit_code=process.returncode)
        except (OSError, ValueError, KeyError) as error:
            stop_reason = str(error)
    if stop_reason is not None:
        result["execution_errors"] = 0 if status == "cancelled" else 1
    result.update(cleanup_complete=True, phase="finished", stop_reason=stop_reason,
                  native_returncode=process.returncode if process is not None else None,
                  logs={name: {"path": str(output / f"{name}.log"), "size_bytes": (output / f"{name}.log").stat().st_size}
                        for name in ("native", "policy") if (output / f"{name}.log").is_file()})
    phase("finished")
    return result
