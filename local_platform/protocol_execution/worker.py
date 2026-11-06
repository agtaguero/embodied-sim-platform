"""One frozen LIBERO case through the existing isolated policy RPC v2."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path
import signal
import stat
import sys
import time

from .contract import (REQUEST_SCHEMA, RESULT_SCHEMA, MAX_REQUEST_BYTES, MAX_RESULT_BYTES,
                       select_case, validate_policy, validate_warmup_evidence, validate_reference_states,
                       reference_scope, REFERENCE_PROFILE, BENCHMARK_PROFILE)
from .native import runtime_identity, create_adapter
from .capture import capture_mode


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def read_json(path, limit=MAX_REQUEST_BYTES, expected_sha256=None):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Worker input must be an absolute regular file")
    with path.open("rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Worker input must be a regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Worker input exceeds its bounded metadata budget")
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("Frozen plan file bytes differ from their SHA256")
    return json.loads(data)


def inputs(request):
    if not isinstance(request, dict) or request.get("schema_version") != REQUEST_SCHEMA:
        raise ValueError("Unknown LIBERO protocol execution request")
    if len(encode(request)) > MAX_REQUEST_BYTES:
        raise ValueError("Worker request exceeds its bounded metadata budget")
    if "frozen_plan" in request:
        if "frozen_plan_path" in request:
            raise ValueError("Exactly one frozen plan input is required")
        frozen = request["frozen_plan"]
    else:
        sha = request.get("frozen_plan_sha256")
        if not isinstance(sha, str) or len(sha) != 64:
            raise ValueError("A frozen plan file byte SHA256 is required")
        frozen = read_json(request["frozen_plan_path"], expected_sha256=sha)
    case, configuration, descriptor = select_case(frozen, request["case_id"], request.get("reference_seed"))
    policy = request["policy_config"]
    integration, protocol = validate_policy(policy, case, configuration, descriptor["id"], request.get("reference_seed"))
    if "integration_plan" in request and request["integration_plan"] != integration:
        raise ValueError("Request integration binding differs from its policy session")
    identity = runtime_identity(request.get("source_path"))
    if request["runtime_identity"] != identity:
        raise ValueError("Current native source/runtime differs from the frozen execution identity")
    capture_mode(request)
    return frozen, case, configuration, descriptor, policy, integration, protocol, identity


def observation_summary(observation, camera_size=256):
    import numpy as np
    from local_platform.integration.schema import jsonable
    expected = {"agentview": "front", "robot0_eye_in_hand": "wrist"}
    if set(observation["images"]) != set(expected):
        raise ValueError("Native LIBERO requires its two distinct real observation cameras")
    images = {}
    for name, camera in observation["images"].items():
        pixels = camera["data"]
        if (camera["role"] != expected[name] or camera["orientation"] != "libero_raw"
                or pixels.shape != (camera_size, camera_size, 3) or pixels.dtype != np.uint8):
            raise ValueError("Native LIBERO camera role, convention or dimensions differ")
        images[name] = {"role": camera["role"], "orientation": camera["orientation"], "shape": list(pixels.shape),
                        "raw_pixels_sha256": hashlib.sha256(pixels.tobytes(order="C")).hexdigest()}
    return {"images": images, "state": jsonable(observation["state"]), "frames": observation["frames"],
            "instruction_sha256": hashlib.sha256(observation["instruction"].encode()).hexdigest()}


def save_images(observation, output, prefix):
    from PIL import Image
    files, encoded = {}, {}
    for name, camera in observation["images"].items():
        buffer = io.BytesIO()
        Image.fromarray(camera["data"][::-1].copy()).save(buffer, format="PNG")
        content = buffer.getvalue()
        if len(content) > 256 * 1024:
            raise ValueError("Native camera PNG exceeds 256 KiB")
        filename = f"{prefix}-{name}.png"
        with (output / filename).open("xb") as stream:
            stream.write(content)
        files[f"{prefix}_{name}"] = {"path": filename, "sha256": hashlib.sha256(content).hexdigest(),
            "size_bytes": len(content), "role": camera["role"], "orientation": "upright", "source_orientation": "libero_raw"}
        encoded["overview" if camera["role"] == "front" else "wrist"] = base64.b64encode(content).decode("ascii")
    return files, encoded


def execute(request, *, client_factory=None, adapter_factory=None, keep_adapter=False):
    """Client injection is for tests; production always uses the existing V2 client."""
    import numpy as np
    from local_platform.evaluation_limits import MAX_ACTION_TRACE_BYTES
    from local_platform.integration.bindings import OUTPUT_PROFILE
    from local_platform.integration.schema import validate_action, validate_observation, jsonable
    from local_platform.policy_client import PolicyClientV2
    from local_platform.media import MediaRecorder

    started = time.monotonic()
    budget = request.get("max_wall_seconds", 7200)
    if type(budget) not in (int, float) or not math.isfinite(budget) or not 1 <= budget <= 7200:
        raise ValueError("Worker wall budget must be in [1,7200] seconds")
    deadline = started + budget
    frozen, case, configuration, descriptor, policy, integration, protocol, identity = inputs(request)
    conditions = protocol["protocol_execution"]
    camera_size = 128 if descriptor["id"] == BENCHMARK_PROFILE else 256
    bound_seed = conditions["seed_binding"]
    output = Path(request["output_dir"])
    if not output.is_absolute() or output.is_symlink():
        raise ValueError("Worker output must be a private absolute directory")
    output.mkdir(parents=True, exist_ok=True)
    client_factory = client_factory or PolicyClientV2
    # The protocol's case ID is already a bounded RPC identity: do not rename it.
    episode_id = case["case_id"]
    adapter = client = trace = context = media = None
    mode = capture_mode(request)
    rows = trace_bytes = rpc_ns = prediction_ns = forwards = physics_steps = 0
    simulation_time = reward = 0.
    success = native_success = terminated = truncated = False
    termination, execution_status, error, stage = "step_limit", "completed", None, "environment"
    trace_digest = hashlib.sha256()
    trace_path = output / "policy-actions.jsonl"
    images, renders, trajectory, metadata = {}, {}, [], {}
    initial_observation = final_observation = None
    policy_rng_state = None
    native_details = versions = None

    def check_budget():
        if time.monotonic() >= deadline:
            raise TimeoutError("Frozen case exceeded its wall-clock budget")

    try:
        trace = trace_path.open("xb")
        stage = "capture"
        media = MediaRecorder(output, mode, fps=20, width=camera_size, height=camera_size,
                              max_frames=configuration["max_steps"] + 2)
        media.start_episode(1)
        stage = "environment"
        check_budget()
        adapter = (adapter_factory or create_adapter)(case, configuration, integration, protocol, output, identity)
        check_budget()
        obs = validate_observation(adapter.reset(bound_seed["policy_seed"], 0))
        metadata = dict(adapter.episode_metadata)
        if (metadata["init_state_index"] != case["scenario"]["init_state_index"]
                or metadata["reference_state_sha256"] != adapter.frozen_reference_state_sha256):
            raise ValueError("Native restored state or warmup differs from the frozen case")
        validate_warmup_evidence(metadata, configuration)
        if descriptor["id"] in (REFERENCE_PROFILE, BENCHMARK_PROFILE):
            validate_reference_states(metadata)
        initial_observation = final_observation = observation_summary(obs, camera_size)
        native_details, versions = adapter.details, adapter.versions
        if mode != "none":
            stage = "capture"
            files, encoded = save_images(obs, output, "before")
            images.update(files)
            renders.update(before_png_base64=encoded["overview"], before_wrist_png_base64=encoded["wrist"])
            # Only the display copy is flipped; model inputs retain LIBERO raw pixels.
            media.capture(obs["images"]["agentview"]["data"][::-1].copy(), step=0, simulation_time=0.)
        success = native_success = bool(metadata["success_after_warmup"]) and conditions["success_after_warmup_scored"]
        terminated = success
        if success:
            termination = "success_after_warmup"
        stage = "policy"
        check_budget()
        client = client_factory(policy["endpoint"], policy["scope"], policy["binding"], policy["token"], integration)
        client.describe(timeout=min(5., max(.01, deadline - time.monotonic())))
        context = client.open_episode("env-0", episode_id, policy_seed=bound_seed["policy_seed"],
                                      timeout=min(5., max(.01, deadline - time.monotonic())))
        for sequence in range(1, configuration["max_steps"] + 1):
            if terminated or truncated:
                break
            check_budget()
            summary = observation_summary(obs, camera_size)
            remaining = max(.01, deadline - time.monotonic())
            begin = time.monotonic_ns()
            stage = "policy"
            prediction = client.act_observation(context, "env-0", episode_id, sequence, obs,
                instruction=obs["instruction"], task_id=case["task_id"],
                rpc_timeout=min(10., remaining), recovery_timeout=min(300., remaining))
            elapsed = time.monotonic_ns() - begin
            rpc_ns += elapsed
            prediction_ns += prediction.prediction_compute_ns
            forwards += int(prediction.chunk_offset == 0 and not request.get("replay_prefix"))
            if prediction.action_profile != OUTPUT_PROFILE:
                raise ValueError("Policy response differs from the frozen semantic action profile")
            command = validate_action(prediction.action)
            period = 1. / integration["source_control_frequency_hz"]
            if not math.isclose(command["sample_period_s"], period, rel_tol=0., abs_tol=1e-9):
                raise ValueError("Policy action sample period differs from the frozen physical IO contract")
            check_budget()
            stage = "environment"
            step = adapter.step(command)
            native_command = np.asarray(step.command)
            if (native_command.shape != (7,) or not np.isfinite(native_command).all()
                    or not math.isfinite(step.reward) or not math.isfinite(step.simulation_time)
                    or step.simulation_time <= simulation_time or type(step.physics_steps) is not int
                    or step.physics_steps <= physics_steps):
                raise ValueError("Native command did not produce a finite, advancing control transition")
            rows += 1
            reward += float(step.reward)
            native_success = bool(step.success)
            success = success or native_success
            terminated = bool(step.terminated) or success
            truncated = bool(step.truncated)
            physics_steps, simulation_time = step.physics_steps, float(step.simulation_time)
            obs = validate_observation(adapter.observation())
            final_observation = observation_summary(obs, camera_size)
            row = {"case_id": case["case_id"], "configuration_id": case["configuration_id"],
                "step": rows, "inference_seq": prediction.inference_seq,
                "observation_payload_sha256": prediction.payload_sha256, "observation_summary": summary,
                "semantic_action": jsonable(command), "action": native_command.tolist(),
                "chunk_id": prediction.chunk_id, "chunk_offset": prediction.chunk_offset,
                "prediction_horizon": prediction.prediction_horizon, "execution_horizon": prediction.execution_horizon,
                "prediction_compute_ns": prediction.prediction_compute_ns, "rpc_elapsed_ns": elapsed,
                "real_forward_for_this_action": prediction.chunk_offset == 0 and not request.get("replay_prefix"),
                "simulation_time_seconds": simulation_time, "physics_steps": physics_steps,
                "native_success": native_success, "native_done": bool(adapter.last_native_transition["done"]),
                "terminated": terminated, "native_truncated": bool(step.truncated), "reward": float(step.reward),
                "native_info": jsonable(step.info or {}), "state_after": adapter.state().tolist()}
            content = encode(row) + b"\n"
            trace_bytes += len(content)
            if trace_bytes > MAX_ACTION_TRACE_BYTES:
                raise ValueError("Native action trace exceeded its bounded artifact budget")
            trace.write(content)
            trace.flush()
            trace_digest.update(content)
            if mode != "none":
                stage = "capture"
                media.capture(obs["images"]["agentview"]["data"][::-1].copy(),
                              step=rows, simulation_time=simulation_time)
            if len(trajectory) < 10 or terminated or truncated or rows == configuration["max_steps"]:
                trajectory.append({key: row[key] for key in ("step", "action", "native_success", "native_done",
                    "simulation_time_seconds", "observation_payload_sha256")})
            if terminated:
                termination = "success" if success else "native_done"
            elif truncated:
                termination = "native_truncated"
        if not terminated and not truncated:
            truncated = True
        stage = "environment"
        check_budget()
        if mode != "none":
            stage = "capture"
            files, encoded = save_images(obs, output, "after")
            images.update(files)
            renders.update(after_png_base64=encoded["overview"], after_wrist_png_base64=encoded["wrist"])
        stage = "environment"
        if runtime_identity(request.get("source_path")) != identity:
            raise ValueError("Native source/runtime identity changed during execution")
        forbidden = ("local_platform.policy_adapter", "local_platform.vla.pi05", "local_platform.vla.groot17", "local_platform.vla.oft")
        if any(name in sys.modules for name in forbidden):
            raise RuntimeError("Environment worker unexpectedly imported model loading code")
    except Exception as exc:
        execution_status, success = "failed", False
        termination = ("cancelled" if isinstance(exc, InterruptedError) else "wall_time_budget"
            if isinstance(exc, TimeoutError) or time.monotonic() >= deadline else "policy_error" if stage == "policy"
            else "media_error" if stage == "capture" else "environment_error")
        error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
    finally:
        if trace is not None:
            trace.close()
        # Cleanup failure must never turn a failed/cancelled case into success.
        for close in ([lambda: client.close_episode(context, "env-0", episode_id, timeout=5.)]
                      if client is not None and context is not None else []) + ([client.close] if client is not None else []) + ([adapter.close] if adapter is not None and not keep_adapter else []):
            try:
                close()
            except Exception as exc:
                if error is None:
                    execution_status, success, termination = "failed", False, "cleanup_error"
                    error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
        if media is not None:
            try:
                if execution_status == "completed":
                    media.close()
                else:
                    media.abort(error["detail"], status="interrupted" if termination == "cancelled" else "error")
            except Exception as exc:
                execution_status, success, termination = "failed", False, "media_error"
                error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
        if execution_status == "completed" and descriptor["id"] == BENCHMARK_PROFILE and not request.get("replay_prefix"):
            try:
                from .rng_evidence import capture
                policy_rng_state = capture(policy, episode_id, output)
            except Exception as exc:
                execution_status, success, termination = "failed", False, "policy_rng_checkpoint_error"
                error = {"type": type(exc).__name__, "detail": str(exc)[:1000]}
    outcome = "SUCCESS" if success else "TASK_FAILURE" if execution_status == "completed" else "EXECUTION_ERROR"
    episode = {"case_id": case["case_id"], "configuration_id": case["configuration_id"], "task_id": case["task_id"],
        "rpc_episode_id": episode_id, "episode_index": case["episode_index"], "eval_seed": case["eval_seed"],
        "seed": bound_seed["policy_seed"], "policy_seed": bound_seed["policy_seed"], "execution_seed_binding": bound_seed,
        "init_state_index": case["scenario"]["init_state_index"],
        "initial_state_file_sha256": case["scenario"]["initial_state_file_sha256"],
        "task_definition_sha256": configuration["task_definition"]["sha256"],
        "success": success, "native_success": native_success, "outcome": outcome, "termination": termination,
        "execution_status": execution_status, "terminated": terminated, "truncated": truncated,
        "control_steps": rows, "steps": rows, "reward": reward, "physics_steps": physics_steps,
        "simulation_time_seconds": simulation_time, "simulation_duration_seconds": simulation_time,
        "rpc_elapsed_ns": rpc_ns, "prediction_compute_ns": prediction_ns, "actual_forward_chunks": forwards,
        "trace": {"path": trace_path.name, "sha256": trace_digest.hexdigest(), "size_bytes": trace_bytes, "rows": rows},
        "initial_observation": initial_observation, "final_observation": final_observation,
        "images": images, "error": error, **metadata}
    provenance = {key: policy["model_identity"][key] for key in ("model_id", "model_manifest_sha256", "weights_sha256")}
    provenance.update(policy_epoch=policy["scope"]["policy_epoch"], integration_plan_sha256=integration["sha256"],
        protocol_sha256=frozen["protocol"]["sha256"], configuration_sha256=case["configuration_sha256"],
        plan_sha256=frozen["sha256"], case_set_sha256=frozen["case_set_sha256"],
        environment_pid=os.getpid(), policy_process_separation=True)
    result = {"schema_version": RESULT_SCHEMA, "execution_status": execution_status, "success": success,
        "policy_rng_state": policy_rng_state,
        "policy_actions_replayed": bool(request.get("replay_prefix")),
        "classification": frozen["classification"], "official_benchmark_score": False, "official_score_available": False,
        **reference_scope(descriptor["id"]),
        "case_id": case["case_id"], "configuration_id": case["configuration_id"], "plan_sha256": frozen["sha256"],
        "runtime_identity": identity, "provenance": provenance, "episodes": [episode],
        "summary": {"episodes": 1, "successes": int(success), "control_steps": rows, "execution_status": execution_status},
        "elapsed_seconds": time.monotonic() - started, "native_details": native_details, "versions": versions,
        "frozen_protocol": {key: descriptor[key] for key in
            ("id", "version", "sha256", "benchmark_id", "scope_basis")},
        "frozen_configuration": configuration, "frozen_case": case,
        "integration_plan": integration, "policy_binding": policy["binding"], "policy_protocol": protocol,
        "capture": mode != "none", "capture_mode": mode,
        "protocol_execution": {"outcome": outcome, "success": success, "termination": termination, "control_steps": rows,
            "case_id": case["case_id"], "configuration_id": case["configuration_id"], "policy_seed": bound_seed["policy_seed"],
            "execution_seed_binding": bound_seed,
            "init_state_index": case["scenario"]["init_state_index"], "warmup_control_steps": metadata.get("warmup_control_steps", 0),
            "actual_forward_chunks": forwards, "official_benchmark_score": False, "classification": frozen["classification"],
            "trajectory_summary": trajectory, "renders": renders, "error": error}}
    if len(encode(result)) > MAX_RESULT_BYTES:
        raise ValueError("Native case result exceeds its bounded metadata budget")
    return result


def main(argv=None):
    if sys.platform == "linux":
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
            raise RuntimeError("Cannot bind worker lifetime to parent")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    request = read_json(args.request)
    if Path(request["output_dir"]).resolve() != args.output_dir.resolve():
        raise ValueError("Output directory differs from the private request")
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    os.environ.setdefault("NUMBA_CACHE_DIR", str(args.output_dir / "numba-cache"))
    os.environ.setdefault("MPLCONFIGDIR", str(args.output_dir / "matplotlib-config"))
    def interrupted(signum, frame):
        raise InterruptedError("Native case cancelled")
    def expired(signum, frame):
        raise TimeoutError("Native case wall-clock budget expired")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGALRM, expired)
    budget = request.get("max_wall_seconds", 7200)
    if type(budget) not in (int, float) or not math.isfinite(budget) or not 1 <= budget <= 7200:
        raise ValueError("Worker wall budget must be in [1,7200] seconds")
    signal.setitimer(signal.ITIMER_REAL, budget)
    try:
        result = execute(request)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    with (args.output_dir / "result.json").open("xb") as stream:
        stream.write(encode(result))
    print(json.dumps({"execution_status": result["execution_status"], "success": result["success"]}), flush=True)
    return 0 if result["execution_status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
