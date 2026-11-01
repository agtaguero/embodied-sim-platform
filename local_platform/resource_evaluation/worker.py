"""Bounded saved-instance evaluation through the unchanged public policy RPC."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import signal
import sys
import time

from local_platform.composed_tasks import worker as task_worker
from local_platform.generation.dataset import file_digest, safe_path
from local_platform.policy_client import PolicyClient
from .contract import digest, validate_contract
from .native import restore_runtime

MAX_REQUEST_BYTES = 8*1024**2
MAX_RESULT_BYTES = 2*1024**2
MAX_TRACE_BYTES = 8*1024**2
ROOT = Path(__file__).resolve().parents[2]


def runtime_identity():
    import mujoco
    import numpy
    sources = [Path(__file__), Path(__file__).with_name("contract.py"), Path(__file__).with_name("native.py"),
               ROOT / "local_platform/generation/composed_panda_push.py", ROOT / "local_platform/generation/dataset.py"]
    value = {"schema_version": "composed-model-evaluation-runtime.v1",
        "source_runtime_identity": task_worker.runtime_identity(),
        "sources": {path.relative_to(ROOT).as_posix(): file_digest(path) for path in sources},
        "versions": {"python": platform.python_version(), "numpy": numpy.__version__, "mujoco": mujoco.__version__}}
    return {**value, "sha256": digest(value)}


def _inputs(request):
    if not isinstance(request, dict) or request.get("schema_version") != "composed-model-evaluation-request.v1":
        raise ValueError("Unknown resource model evaluation request")
    if len(_encode(request)) > MAX_REQUEST_BYTES:
        raise ValueError("Evaluation request exceeds 8 MiB")
    contract = validate_contract(request["frozen_contract"])
    binding = request["resource_binding"]
    if (binding.get("schema_version") != "resource-evaluation-binding.v1"
            or binding.get("identity_sha256") != digest({key: value for key, value in binding.items() if key != "identity_sha256"})):
        raise ValueError("Resource binding identity differs")
    identity = runtime_identity()
    if binding.get("runtime_identity") != identity["source_runtime_identity"] or binding.get("evaluation_runtime_identity") != identity:
        raise ValueError("Source task or evaluation implementation differs from the frozen runtime")
    package = Path(request["resource_inputs_root"])
    if not package.is_absolute() or package.is_symlink() or not package.is_dir():
        raise ValueError("Resource inputs require an existing private absolute package root")
    files = binding.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= 4096:
        raise ValueError("Resource inputs require a bounded nonempty file inventory")
    paths = set()
    for item in files:
        path = safe_path(package, item["path"])
        if (item["path"] in paths or not path.is_file() or path.stat().st_size != item["size_bytes"]
                or file_digest(path) != item["sha256"]):
            raise ValueError("Materialized resource inputs differ from the frozen inventory")
        paths.add(item["path"])
    actual = {path.relative_to(package).as_posix() for path in package.rglob("*") if path.is_file() or path.is_symlink()}
    if actual != paths:
        raise ValueError("Private input package contains undeclared files")
    entries = binding.get("instances")
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError("One saved instance per model evaluation run is required")
    config = request["policy_config"]
    if (config["binding"].get("io_profile_id") != contract["io_profile_id"]
            or config["binding"].get("policy_adapter_release_id") != contract["algorithm"]
            or config.get("integration_plan") is not None):
        raise ValueError("Policy endpoint must use the frozen genuine v1 checkpoint contract")
    return contract, binding, identity, package, entries[0], config


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _save_images(runtime, output, prefix):
    from PIL import Image
    result, encoded = {}, {}
    for role, pixels in runtime.last_images.items():
        buffer = io.BytesIO()
        Image.fromarray(pixels).save(buffer, format="PNG")
        content = buffer.getvalue()
        if len(content) > 256*1024:
            raise ValueError("Rendered PNG exceeds 256 KiB")
        filename = f"{prefix}-{role}.png"
        with (output / filename).open("xb") as stream:
            stream.write(content)
        result[f"{prefix}_{role}"] = {"path": filename, "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}
        encoded[role] = base64.b64encode(content).decode("ascii")
    return result, encoded


def execute(request, *, client_factory=PolicyClient, recorder=None):
    """The injected client is a test seam; production CLI always uses PolicyClient."""
    started = time.monotonic()
    contract, binding, identity, package, entry, config = _inputs(request)
    budget = request.get("max_wall_seconds", 600)
    if type(budget) not in (int, float) or not math.isfinite(budget) or not 1 <= budget <= 7200:
        raise ValueError("Worker wall budget must be in [1,7200] seconds")
    deadline = started+budget
    output = Path(request["output_dir"])
    if not output.is_absolute() or output.is_symlink():
        raise ValueError("Evaluation output requires a private absolute directory")
    output.mkdir(parents=True, exist_ok=True)
    case = entry["instance"]["version_id"]
    episode_id = "case-"+hashlib.sha256(case.encode()).hexdigest()
    client = runtime = trace = None
    context = None
    rows, trace_bytes, rpc_ns, prediction_ns, forwards = 0, 0, 0, 0, 0
    trace_digest = hashlib.sha256()
    images, renders, trajectory = {}, {}, []
    success, termination, error, execution_status = False, "time_limit", None, "completed"
    predicate = None
    initial_observation = final_observation = None
    trace_path = output / "policy-actions.jsonl"
    stage = "environment"
    try:
        trace = trace_path.open("xb")
        runtime = restore_runtime(entry, package, identity["source_runtime_identity"], contract=contract, deadline=deadline)
        restored = runtime.integration_state()
        initial_observation = runtime.observation()
        model_observation = runtime.policy_observation()
        if not (restored == runtime.integration_state()).all():
            raise RuntimeError("Initial policy observation changed the restored state")
        if recorder is not None:
            recorder.begin(model_observation, restored, initial_observation)
        if contract["capture"]:
            files, encoded = _save_images(runtime, output, "before")
            images.update(files)
            renders.update(before_png_base64=encoded["overview"], before_wrist_png_base64=encoded["wrist"])
        stage = "policy"
        client = client_factory(config["endpoint"], config["scope"], config["binding"], config["token"])
        descriptor = client.describe(timeout=min(5., max(.01, deadline-time.monotonic())))
        if (descriptor.prediction_horizon != contract["timing"]["prediction_horizon"]
                or descriptor.execution_horizon != contract["timing"]["execution_horizon"]):
            raise ValueError("Policy descriptor horizons differ from the frozen experimental transfer")
        context = client.open_episode("env-0", episode_id, policy_seed=contract["policy_seed"])
        stage = "environment"
        for sequence in range(1, contract["max_steps"]+1):
            runtime.check_budget()
            remaining = max(.01, deadline-time.monotonic())
            begin = time.monotonic_ns()
            stage = "policy"
            prediction = client.act(context, "env-0", episode_id, sequence, model_observation,
                task_context={"instruction_id": entry["task"]["version_id"], "instruction_text": contract["instruction_text"],
                              "locale": contract["instruction_locale"], "context_version": contract["profile"]},
                rpc_timeout=min(10., remaining), recovery_timeout=min(300., remaining))
            elapsed = time.monotonic_ns()-begin
            stage = "environment"
            step = runtime.step_policy(prediction.action)
            rows += 1
            rpc_ns += elapsed
            prediction_ns += prediction.prediction_compute_ns
            forwards += int(prediction.chunk_offset == 0)
            predicate, success = step["predicate"], step["success"]
            row = {"step": sequence, "inference_seq": prediction.inference_seq,
                "observation_payload_sha256": prediction.payload_sha256,
                "chunk_id": prediction.chunk_id, "chunk_offset": prediction.chunk_offset,
                "prediction_horizon": prediction.prediction_horizon, "execution_horizon": prediction.execution_horizon,
                "rpc_elapsed_ns": elapsed, "prediction_compute_ns": prediction.prediction_compute_ns,
                "real_forward_for_this_action": prediction.chunk_offset == 0,
                "observation_summary": {"tensor_sha256": {key: hashlib.sha256(value.tobytes(order="C")).hexdigest()
                    for key, value in model_observation.items()}, "encoded_state": {key: value.tolist()
                    for key, value in model_observation.items() if value.ndim == 1},
                    "wrist_world_camera": runtime.last_wrist_pose},
                "simulation_time_seconds": runtime.data.time-initial_observation["simulation_seconds"],
                "physics_steps": sequence*runtime.p["control_substeps"], **step}
            content = _encode(row)+b"\n"
            trace_bytes += len(content)
            if trace_bytes > MAX_TRACE_BYTES:
                raise ValueError("Bounded action trace exceeds 8 MiB")
            trace.write(content); trace.flush(); trace_digest.update(content)
            summary = {key: row[key] for key in ("step", "raw_action", "applied", "observation_payload_sha256", "simulation_time_seconds", "success")}
            if len(trajectory) < 10:
                trajectory.append(summary)
            elif sequence == contract["max_steps"] or success:
                trajectory.append(summary)
            final_observation = step["observation"]
            next_observation = None
            if recorder is not None:
                # Passive boundary observation: no extra reset, policy call or physics step.
                next_observation = runtime.policy_observation()
                recorder.transition(row, next_observation, runtime.integration_state())
            if success:
                termination = "success"
                break
            if sequence < contract["max_steps"]:
                model_observation = next_observation if recorder is not None else runtime.policy_observation()
        runtime.render_pair()
        if contract["capture"]:
            files, encoded = _save_images(runtime, output, "after")
            images.update(files)
            renders.update(after_png_base64=encoded["overview"], after_wrist_png_base64=encoded["wrist"])
        if runtime_identity() != identity:
            raise RuntimeError("Evaluation or source runtime changed during execution")
    except Exception as exc:
        execution_status = "failed"
        termination = "wall_time_budget" if time.monotonic() >= deadline else "policy_error" if stage == "policy" else "environment_error"
        error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
        success = False
        if runtime is not None:
            final_observation = runtime.observation()
    finally:
        if trace is not None:
            trace.close()
        if client is not None:
            if context is not None:
                try:
                    client.close_episode(context, "env-0", episode_id, timeout=5.)
                except Exception as exc:
                    if error is None:
                        execution_status, success, termination = "failed", False, "policy_error"
                        error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
            client.close()
        if runtime is not None:
            runtime.close()
    episode = {"case_id": case, "instance_version_id": case, "seed": entry["instance"]["data"]["seed"],
        "seed_text": str(entry["instance"]["data"]["seed"]), "policy_seed": contract["policy_seed"],
        "success": success, "termination": termination, "control_steps": rows, "steps": rows,
        "reward": 0., "reward_available": False, "terminated": success, "truncated": termination == "time_limit",
        "initial_snapshot_sha256": entry["snapshot"]["sha256"], "snapshot_restored_exactly": runtime is not None,
        "initial_observation": initial_observation, "final_observation": final_observation,
        "predicate": predicate, "error": error,
        "trace": {"path": trace_path.name, "sha256": trace_digest.hexdigest(), "size_bytes": trace_bytes, "rows": rows},
        "images": images, "rpc_elapsed_ns": rpc_ns, "prediction_compute_ns": prediction_ns,
        "actual_forward_chunks": forwards, "simulation_time_seconds":
            (final_observation["simulation_seconds"]-initial_observation["simulation_seconds"])
            if initial_observation is not None and final_observation is not None else 0.}
    model = config.get("model_identity", {})
    provenance = {"model_id": config["binding"]["model_id"],
        "model_manifest_sha256": config["binding"]["model_manifest_sha256"],
        "weights_sha256": model.get("weights_sha256"), "policy_epoch": config["scope"]["policy_epoch"],
        "resource_binding_identity_sha256": binding["identity_sha256"]}
    result = {"schema_version": "composed-model-evaluation-result.v1", "execution_status": execution_status,
        "success": success, "official_benchmark_score": False, "episodes": [episode],
        "summary": {"episodes": 1, "successes": int(success), "control_steps": rows, "execution_status": execution_status},
        "runtime_identity": identity, "contract_sha256": contract["sha256"], "provenance": provenance,
        "elapsed_seconds": time.monotonic()-started,
        "resource_evaluation": {"outcome": "SUCCESS" if success else "TASK_FAILURE" if execution_status == "completed" else "EXECUTION_ERROR",
            "success": success, "termination": termination, "control_steps": rows,
            "official_benchmark_score": False, "transfer_profile": contract, "provenance": provenance,
            "seed": episode["seed"], "seed_text": episode["seed_text"], "policy_seed": contract["policy_seed"],
            "instance_version_id": case, "snapshot_sha256": entry["snapshot"]["sha256"],
            "trajectory_summary": trajectory, "predicate": predicate, "renders": renders, "error": error}}
    if len(_encode(result)) > MAX_RESULT_BYTES:
        raise ValueError("Evaluation result exceeds 2 MiB")
    return result


def main(argv=None, *, executor=execute):
    # A killed parent must not leave this worker holding input leases or render resources.
    if sys.platform == "linux":
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
            raise RuntimeError("Cannot bind evaluation worker lifetime to its parent")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    mesa = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")
    if mesa.is_file():
        os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", str(mesa))
    request = task_worker._read_request(args.request)
    if Path(request["output_dir"]).resolve() != args.output_dir.resolve():
        raise ValueError("Output directory differs from the private request")
    task_worker._configure_render_device()
    result = executor(request)
    with (args.output_dir / "result.json").open("xb") as stream:
        stream.write(_encode(result))
    print(json.dumps({"execution_status": result["execution_status"], "success": result["success"]}), flush=True)
    return 0 if result["execution_status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
