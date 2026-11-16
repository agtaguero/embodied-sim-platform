"""One process per real local run. JSONL progress; immutable terminal result."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def emit(kind: str, **values):
    print(json.dumps({"type": kind, **values}, ensure_ascii=False, allow_nan=False), flush=True)


def version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def settings(spec):
    normalized = dict(spec)
    for field in ("benchmark", "task", "backend", "policy"):
        normalized[field] = spec.get(field + "_id", spec.get(field))
    normalized["policy"] = normalized["policy"] or "random"
    normalized["capture_mode"] = spec.get("capture_mode", "none")
    if normalized["capture_mode"] not in {"none", "preview", "video"}:
        raise ValueError("capture_mode must be none, preview, or video")
    for field, default, low, high in (("episodes", 3, 1, 100), ("max_steps", 200, 1, 20000), ("seed", 0, 0, 2**31 - 1)):
        value = spec.get(field, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{field} must be an integer in [{low}, {high}]")
        normalized[field] = value
    return normalized


def record(trajectory, episode, step, observation):
    import numpy as np
    if episode != 0 or len(trajectory) >= 1001:
        return
    values = np.asarray(observation, dtype=float).reshape(-1)[:8]
    if not np.all(np.isfinite(values)):
        raise RuntimeError("Non-finite observation from simulator")
    trajectory.append({"step": step, "values": values.tolist()})


def capture_frame(media, render, step, simulation_time):
    if media is not None and media.should_capture(simulation_time):
        media.capture(render(), step=step, simulation_time=simulation_time)


def main():
    # A local service crash must not leave a native simulator holding the GPU.
    # prctl also covers SIGKILL of the API process, which ordinary finally cannot.
    if sys.platform == "linux":
        import ctypes
        import signal
        parent_pid = os.getppid()
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Could not install parent-death signal")
        if os.getppid() != parent_pid:
            raise SystemExit("Parent exited during worker startup")
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--policy-config", type=Path)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("NUMBA_CACHE_DIR", str(args.output_dir / "numba-cache"))
    os.environ.setdefault("MUJOCO_GL", "egl")
    started = time.time()
    shutdown_callbacks = []
    exit_code = 1
    media = None
    try:
        spec = settings(json.loads(args.spec.read_text()))
        from local_platform.native.media import MediaRecorder
        media = MediaRecorder(args.output_dir, spec["capture_mode"])
        from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, manifest_digest
        from local_platform.runners import NATIVE_RUNNERS
        if spec["benchmark"] not in ACTIVE_BENCHMARKS:
            raise ValueError("Retired test benchmark cannot start a new run")
        if spec.get("task_manifest_sha256") and manifest_digest(spec["benchmark"]) != spec["task_manifest_sha256"]:
            raise ValueError("Task manifest differs from the frozen run")
        evaluation = spec.get("purpose") == "model_evaluation"
        kind = "model_evaluation" if evaluation else "environment_smoke_test"
        emit("log", level="info", message=f"Real local runtime: {spec['benchmark']} / {spec['task']} / {spec['backend']}. Purpose: {kind}.")
        if evaluation:
            if not args.policy_config:
                raise ValueError("Model evaluation requires an isolated remote policy process")
            policy_config = json.loads(args.policy_config.read_text())
            if policy_config.get("integration_plan"):
                from local_platform.runners.model_evaluation import run
                episodes, trajectory, versions, details = run(spec, emit, record, policy_config, media,
                                                              output_dir=args.output_dir, source_path=spec.get("source_path"))
            elif spec["benchmark"] == "libero":
                from local_platform.runners.libero_evaluation import run
                episodes, trajectory, versions, details = run(spec, emit, record, policy_config, media,
                                                              output_dir=args.output_dir, source_path=spec.get("source_path"))
            else:
                raise ValueError("No registered model adapter for this benchmark")
        elif spec["benchmark"] == "libero" and spec["backend"] == "mujoco":
            from local_platform.runners.libero import run
            episodes, trajectory, versions, details = run(spec, emit, record, media=media, output_dir=args.output_dir,
                                                          source_path=spec.get("source_path"))
        elif spec["benchmark"] in NATIVE_RUNNERS:
            expected_backend = "mujoco" if spec["benchmark"] == "robocasa" else "sapien"
            if spec["backend"] != expected_backend:
                raise ValueError("Wrong backend for this native benchmark")
            from importlib import import_module
            runner = import_module("local_platform.runners." + spec["benchmark"])
            episodes, trajectory, versions, details = runner.run(spec, emit, record, media=media)
        else:
            raise ValueError("Benchmark is not part of the active robotics catalog")
        # Finalize clips before emitting success or allowing Kit's os._exit path.
        media.close()
        details.update(capture_mode=spec["capture_mode"], media_time_basis="simulation", task_manifest_sha256=spec.get("task_manifest_sha256"))
        known = [item["success"] for item in episodes if item["success"] is not None]
        result = {
            "validation_kind": kind, "episodes": episodes, "trajectory": trajectory,
            "summary": {"episodes": len(episodes), "completed_episodes": len(episodes), "mean_reward": sum(item["reward"] for item in episodes) / len(episodes),
                        "mean_steps": sum(item["steps"] for item in episodes) / len(episodes), "total_steps": sum(item["steps"] for item in episodes),
                        "success_rate": sum(known) / len(known) if known else None, "duration_seconds": time.time() - started},
            "provenance": {"benchmark": spec["benchmark"], "task": spec["task"], "backend": spec["backend"], "policy": spec["policy"], "seed": spec["seed"], "versions": versions,
                           "python": sys.version.split()[0], "executable": sys.executable, "is_mock": False, "eligible_for_comparison": evaluation, **details},
        }
        temp = args.output_dir / "result.json.tmp"
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        temp.replace(args.output_dir / "result.json")
        emit("result", result_path=str(args.output_dir / "result.json"), summary=result["summary"], validation_kind=kind)
        exit_code = 0
        return 0
    except Exception as exc:
        if media is not None:
            media.abort(f"{type(exc).__name__}: {exc}")
        emit("log", level="error", message=f"{type(exc).__name__}: {exc}")
        traceback.print_exc(file=sys.stderr)
        return 1
    finally:
        if media is not None and not media._closed:
            media.close(status="interrupted")
        # Isaac Kit fast shutdown may terminate the process here. The result is
        # already atomic and flushed; failures retain a nonzero process status.
        for shutdown in reversed(shutdown_callbacks):
            shutdown(exit_code=exit_code)


if __name__ == "__main__":
    raise SystemExit(main())
