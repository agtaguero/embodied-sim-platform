#!/usr/bin/env python3
"""QA-only native reference versus a completed remote-policy platform run.

This script intentionally loads a registered linear-tanh checkpoint directly in
its own reference process. Production environment workers never use this path.
It validates one local baseline/protocol, not VLA or external benchmark parity.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import inspect
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import time

ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
sys.path.insert(0, str(ROOT))

PROTOCOL = {
    "id": "inverted-pendulum-baseline.v1", "benchmark_id": "mujoco",
    "task_id": "InvertedPendulum-v5", "backend_id": "mujoco", "episodes": 10,
    "max_steps": 200, "seed": 100000, "metric": "survival_to_horizon",
    "success_definition": "No native termination during 200 control steps",
    "kind": "NATIVE_PLATFORM_PROTOCOL", "io_profile_id": "inverted-pendulum-state-v1",
}
ATOL = 1e-10
RTOL = 1e-9
LIMITATIONS = [
    "QA-only direct checkpoint inference; production evaluation remains an independent gRPC policy process.",
    "Uses the same validated linear-tanh adapter; this is not an independent model-mathematics implementation.",
    "Covers this registered continuous-control checkpoint, 10 fixed cases and the first episode's recorded observations.",
    "Does not establish VLA performance, external L4 acceptance, LIBERO parity, GPU determinism or all-benchmark compatibility.",
    "No reference rendering; recorded platform video is not compared pixel by pixel.",
]


def identifier(value):
    if not re.fullmatch(r"[0-9a-f]{16}", value):
        raise argparse.ArgumentTypeError("IDs must contain exactly 16 lowercase hexadecimal characters")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def digest_json(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def read_json(path, maximum=4 * 1024 * 1024):
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError(f"JSON artifact exceeds size limit: {path.name}")
    value = json.loads(raw, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Non-finite JSON: {value}")))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path.name}")
    return value


def contained_path(base, *parts):
    path = base.joinpath(*parts).resolve(strict=True)
    if not path.is_relative_to(base.resolve(strict=True)):
        raise ValueError("Artifact path escapes its fixed local data directory")
    return path


def registry_record(path, table, record_id):
    if table not in {"runs", "models"}:
        raise ValueError("Unknown registry")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        row = connection.execute(f"SELECT payload FROM {table} WHERE id=?", (record_id,)).fetchone()
    if row is None:
        raise ValueError(f"Registered {table} record does not exist")
    return json.loads(row[0])


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def policy_code_hash():
    names = ("policy_adapter.py", "policy_runtime.py", "policy_client.py", "rpc/policy_pb2.py", "rpc/policy_pb2_grpc.py")
    files = {f"local_platform/{name}": sha256(ROOT / "local_platform" / name) for name in names}
    return digest_json(files), files


def run_reference(adapter):
    """Independent native reset/step loop; no production runner or RPC client."""
    import gymnasium as gym
    import numpy as np

    env = gym.make("InvertedPendulum-v5")
    episodes, trajectory = [], []
    try:
        require(env.action_space.shape == (1,) and env.observation_space.shape == (4,), "Native IO shape changed")
        require(np.array_equal(env.action_space.low, [-3.]) and np.array_equal(env.action_space.high, [3.]), "Native action bounds changed")
        native_class = type(env.unwrapped)
        native_source = Path(inspect.getfile(native_class)).resolve()
        xml_path = Path(env.unwrapped.fullpath).resolve()
        native = {
            "entry_point": f"{native_class.__module__}.{native_class.__name__}",
            "source_file": str(native_source), "source_sha256": sha256(native_source),
            "xml_file": str(xml_path), "xml_sha256": sha256(xml_path),
            "physics_timestep_seconds": float(env.unwrapped.model.opt.timestep),
            "frame_skip": int(env.unwrapped.frame_skip), "control_period_seconds": float(env.unwrapped.dt),
            "observation_transport_dtype": "FLOAT32", "recorded_observation_dtype": "FLOAT64",
            "action_dtype": "FLOAT32", "render_mode": None,
        }
        for index, seed in enumerate(range(100000, 100010)):
            observation, _ = env.reset(seed=seed)
            total = 0.
            terminated = truncated = False
            if index == 0:
                trajectory.append({"step": 0, "values": np.asarray(observation, dtype=float).tolist()})
            for step in range(1, 201):
                action = adapter.predict(np.asarray(observation, dtype="<f4"))
                observation, reward, terminated, native_truncated, _ = env.step(action)
                total += float(reward)
                require(math.isfinite(total) and bool(np.isfinite(observation).all()), "Native reference produced non-finite data")
                # Native Gym horizon is 1000; this registered platform protocol is 200.
                truncated = bool(native_truncated or (step == 200 and not terminated))
                if index == 0:
                    trajectory.append({"step": step, "values": np.asarray(observation, dtype=float).tolist()})
                if terminated or truncated:
                    break
            success = step == 200 and not terminated
            episodes.append({"episode": index + 1, "case_id": f"case-{seed}", "seed": seed,
                "reward": total, "steps": step, "success": bool(success), "terminated": bool(terminated),
                "truncated": truncated, "outcome": "SUCCESS" if success else "TASK_FAILURE", "policy_error": None})
    finally:
        env.close()
    return episodes, trajectory, native


def compare(platform_result, episodes, trajectory):
    import numpy as np

    recorded = platform_result.get("episodes", [])
    require(len(recorded) == len(episodes) == 10, "Comparison requires all ten recorded episodes")
    episode_checks = []
    exact_fields = ("episode", "case_id", "seed", "steps", "success", "terminated", "truncated", "outcome", "policy_error")
    for actual, reference in zip(recorded, episodes):
        mismatches = {key: {"platform": actual.get(key), "reference": reference[key]} for key in exact_fields if actual.get(key) != reference[key]}
        reward_error = abs(float(actual["reward"]) - reference["reward"])
        reward_matches = math.isclose(float(actual["reward"]), reference["reward"], abs_tol=ATOL, rel_tol=RTOL)
        episode_checks.append({"episode": reference["episode"], "case_id": reference["case_id"],
            "passed": not mismatches and reward_matches, "reward_absolute_error": reward_error,
            "exact_field_mismatches": mismatches, "platform": actual, "reference": reference})
    actual_trajectory = platform_result.get("trajectory", [])
    require(len(actual_trajectory) == len(trajectory), "First-episode trajectory length differs")
    trajectory_checks = []
    for actual, reference in zip(actual_trajectory, trajectory):
        actual_values = np.asarray(actual["values"], dtype=np.float64)
        reference_values = np.asarray(reference["values"], dtype=np.float64)
        require(actual_values.shape == reference_values.shape == (4,), "Recorded first-episode observation shape differs")
        require(bool(np.isfinite(actual_values).all()), "Platform trajectory contains non-finite values")
        error = np.abs(actual_values - reference_values)
        matches = actual["step"] == reference["step"] and bool(np.allclose(actual_values, reference_values, atol=ATOL, rtol=RTOL))
        trajectory_checks.append({"step": reference["step"], "passed": matches,
            "max_absolute_error": float(error.max()), "absolute_errors": error.tolist(),
            "platform_values": actual_values.tolist(), "reference_values": reference_values.tolist()})
    mean_reward = sum(item["reward"] for item in episodes) / 10
    success_rate = sum(item["success"] for item in episodes) / 10
    summary = platform_result["summary"]
    summary_matches = (math.isclose(summary["mean_reward"], mean_reward, abs_tol=ATOL, rel_tol=RTOL)
        and math.isclose(summary["success_rate"], success_rate, abs_tol=ATOL, rel_tol=RTOL)
        and summary["total_steps"] == sum(item["steps"] for item in episodes))
    passed = summary_matches and all(item["passed"] for item in episode_checks + trajectory_checks)
    return {
        "passed": passed, "tolerance": {"absolute": ATOL, "relative": RTOL, "integer_boolean_identity_fields": "exact"},
        "episode_count": len(episode_checks), "matched_episodes": sum(item["passed"] for item in episode_checks),
        "first_episode_samples": len(trajectory_checks), "first_episode_observation_components": 4,
        "matched_trajectory_samples": sum(item["passed"] for item in trajectory_checks),
        "max_reward_absolute_error": max(item["reward_absolute_error"] for item in episode_checks),
        "max_observation_absolute_error": max(item["max_absolute_error"] for item in trajectory_checks),
        "summary_matches": summary_matches, "reference_mean_reward": mean_reward,
        "reference_success_rate": success_rate, "reference_total_steps": sum(item["steps"] for item in episodes),
        "episodes": episode_checks, "first_episode_trajectory": trajectory_checks,
    }


def validate(model_id, run_id):
    from local_platform.policy_adapter import LinearTanhPolicy
    import mujoco

    data = (ROOT / ".local-data").resolve(strict=True)
    model_dir = contained_path(data, "models", model_id)
    run_dir = contained_path(data, "runs", run_id)
    model_record = registry_record(contained_path(data, "models.sqlite3"), "models", model_id)
    run_record = registry_record(contained_path(data, "platform.sqlite3"), "runs", run_id)
    require(model_record.get("id") == model_id and model_record.get("status") == "READY", "A READY registered model is required")
    require(run_record.get("id") == run_id and run_record.get("status") == "succeeded", "A successful registered run is required")
    require(run_record.get("purpose") == "model_evaluation" and run_record.get("model_id") == model_id, "Run is not this model's evaluation")
    weights = contained_path(model_dir, "weights.safetensors")
    manifest_path = contained_path(model_dir, "manifest.json")
    validation_path = contained_path(model_dir, "validation.json")
    result_path = contained_path(run_dir, "result.json")
    spec_path = contained_path(run_dir, "spec.json")
    result = read_json(result_path)
    manifest = read_json(manifest_path, 65536)
    validation = read_json(validation_path)
    spec = read_json(spec_path)
    require(result == run_record.get("result"), "Result artifact differs from persisted successful run")
    require(result.get("validation_kind") == "model_evaluation", "Result is not a model evaluation")
    provenance = result["provenance"]
    require(provenance.get("inference_mode") == "REMOTE_GRPC" and provenance.get("policy_process_separation") is True,
            "Recorded run does not establish independent remote-policy execution")
    require(provenance.get("is_mock") is False and provenance.get("case_coverage") == 1., "A real complete fixed-case run is required")
    binding = run_record["execution_binding"]["policy"]
    for key, expected in (("model_id", model_id), ("weights_sha256", sha256(weights)), ("model_manifest_sha256", digest_json(manifest))):
        require(provenance.get(key) == binding.get(key) == expected, f"Frozen {key} does not match artifacts")
    require(model_record.get("weights_sha256") == provenance["weights_sha256"]
        and model_record.get("manifest_sha256") == provenance["model_manifest_sha256"], "Model registry identity mismatch")
    require(manifest.get("id") == model_id, "Manifest belongs to another model")
    require(validation.get("valid") is True and validation.get("weights_sha256") == provenance["weights_sha256"]
        and validation.get("manifest_sha256") == provenance["model_manifest_sha256"], "Registered validation evidence mismatch")
    require(binding.get("protocol") == provenance.get("evaluation_protocol") == PROTOCOL, "Fixed protocol differs")
    require(binding.get("protocol_sha256") == provenance.get("protocol_sha256") == digest_json(PROTOCOL), "Protocol digest differs")
    for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed"):
        require(spec.get(key) == run_record.get(key) == PROTOCOL[key], f"Frozen request differs for {key}")
    versions = {name: importlib.metadata.version(name) for name in ("numpy", "gymnasium", "mujoco", "safetensors", "grpcio", "protobuf")}
    for name, version in provenance["versions"].items():
        require(versions.get(name) == version, f"Native package version differs: {name}")
    for name, version in binding["runtime"]["versions"].items():
        require(versions.get(name) == version, f"Policy package version differs: {name}")
    require(sys.version.split()[0] == provenance["python"] == binding["runtime"]["python_version"], "Python version differs")
    code_digest, policy_files = policy_code_hash()
    require(code_digest == binding["runtime"]["code_sha256"], "Current policy source differs from frozen execution binding")
    adapter = LinearTanhPolicy(weights, manifest_path)
    episodes, trajectory, native = run_reference(adapter)
    comparison = compare(result, episodes, trajectory)
    require("local_platform.runners.evaluation" not in sys.modules and "local_platform.worker" not in sys.modules
            and "local_platform.policy_client" not in sys.modules, "Reference must not import the production runner/client")
    libraries = sorted(Path(mujoco.__file__).resolve().parent.glob("libmujoco.so*"))
    return {
        "schema_version": "local-model-reference.v1", "passed": comparison["passed"],
        "model_id": model_id, "run_id": run_id, "model_kind": "continuous_control_baseline", "protocol": PROTOCOL,
        "scope": "Same registered linear-tanh checkpoint: independent native Gym loop versus recorded remote gRPC model evaluation",
        "limitations": LIMITATIONS, "comparison": comparison,
        "identity": {"weights_sha256": provenance["weights_sha256"], "manifest_sha256": provenance["model_manifest_sha256"],
            "protocol_sha256": provenance["protocol_sha256"], "platform_result_sha256": sha256(result_path),
            "platform_spec_sha256": sha256(spec_path), "registered_validation_sha256": sha256(validation_path)},
        "reference_runtime": {"python": sys.version.split()[0], "executable": sys.executable, "packages": versions,
            "native_environment": native, "mujoco_libraries": [{"path": str(path), "sha256": sha256(path)} for path in libraries]},
        "code": {"reference_script": str(Path(__file__).resolve()), "reference_script_sha256": sha256(__file__),
            "policy_runtime_code_sha256": code_digest, "matches_frozen_policy_code": True, "policy_files": policy_files,
            "platform_runner_current_sha256": sha256(ROOT / "local_platform/runners/evaluation.py"),
            "platform_worker_current_sha256": sha256(ROOT / "local_platform/worker.py"),
            "native_code_hash_scope": "Installed native source/XML/library at reference time; original run records package versions, not these individual source hashes."},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", required=True, type=identifier)
    parser.add_argument("--run-id", required=True, type=identifier)
    args = parser.parse_args()
    started = time.monotonic()
    try:
        report = validate(args.model_id, args.run_id)
    except Exception as exc:
        report = {"schema_version": "local-model-reference.v1", "passed": False, "model_id": args.model_id,
            "run_id": args.run_id, "error_type": type(exc).__name__, "error": str(exc), "limitations": LIMITATIONS}
    report.update(validated_at=datetime.now(timezone.utc).isoformat(), duration_seconds=time.monotonic() - started)
    output_dir = ROOT / "validation-local"
    output_dir.mkdir(exist_ok=True)
    require(output_dir.resolve() == output_dir, "Report directory must not redirect outside the project")
    output = output_dir / f"reference-{args.run_id}.json"
    require(not output.is_symlink(), "Report file must not be a symlink")
    temporary = output.with_suffix(".json.tmp")
    require(not temporary.is_symlink(), "Temporary report must not be a symlink")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(output)
    print(json.dumps({"passed": report["passed"], "report": str(output), "error": report.get("error"),
        "comparison": {key: value for key, value in report.get("comparison", {}).items() if key not in {"episodes", "first_episode_trajectory"}}}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
