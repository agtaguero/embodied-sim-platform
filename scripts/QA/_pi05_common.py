"""Independent QA helpers; deliberately imports no platform implementation."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import math
from pathlib import Path
import select
import struct
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
OPENPI_REVISION = "215abfb217dbac7d5f1273282331b9b1866c0479"
LIBERO_REVISION = "8f1084e3132a39270c3a13ebe37270a43ece2a01"
BASELINE_ID = "fb8b1c35d24f472a"
TASK = "LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket"
MAX_PACKET = 4 * 1024 * 1024
STATE_FIELDS = ("robot0_eef_pos", "robot0_eef_quat", "robot0_gripper_qpos")
CAMERAS = ("agentview_image", "robot0_eye_in_hand_image")


def read_json(path):
    return json.loads(Path(path).read_text())


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for data in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def verify_assets(baseline_dir):
    """Verify native assets before the official initial-state pickle loader."""
    expected = read_json(Path(baseline_dir) / "result.json")["provenance"]["source"]
    verified = {}
    for name in ("assets", "bddl_files", "init_files"):
        directory = ROOT / ".runtimes/sources/libero-source/libero/libero" / name
        digest = hashlib.sha256()
        files = total = 0
        for path in sorted(directory.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                digest.update(path.relative_to(directory).as_posix().encode() + b"\0" + sha256(path).encode() + b"\n")
                files += 1
                total += path.stat().st_size
        actual = {"sha256": digest.hexdigest(), "files": files, "bytes": total}
        if any(actual[key] != expected[name][key] for key in actual):
            raise ValueError("Native LIBERO asset identity differs: " + name)
        verified[name] = actual
    return verified


def verify_checkout(path, revision):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()
    if git("rev-parse", "HEAD") != revision or git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("QA requires the unchanged, frozen official source: " + str(path))


def official_functions(path, names, namespace):
    """Compile whole original function bodies, without rewriting their AST."""
    tree = ast.parse(Path(path).read_text())
    selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    if {node.name for node in selected} != set(names):
        raise ValueError("Official example function set changed")
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *selected], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), namespace)


def preflight(baseline_dir, *, verify_weight_bytes=False):
    baseline_dir = Path(baseline_dir)
    result = read_json(baseline_dir / "result.json")
    episode = result["episodes"][0]
    provenance = result["provenance"]
    protocol = provenance["evaluation_protocol"]
    required = {"task_id": TASK, "seed": 42, "init_state_index": 0, "episodes": 1,
                "max_steps": 520, "warmup_steps": 10, "warmup_action": [0.] * 6 + [-1.],
                "control_frequency_hz": 20, "image_convention": "raw_opengl"}
    if len(result["episodes"]) != 1 or any(protocol.get(key) != value for key, value in required.items()):
        raise ValueError("Baseline differs from the fixed task0/init0/seed42 protocol")
    validation = provenance["policy_validation"]
    if (validation["prediction_horizon"], validation["execution_horizon"]) != (10, 5):
        raise ValueError("Baseline is not the H10/execute5 policy")
    trace_path = baseline_dir / "policy-actions.jsonl"
    if sha256(trace_path) != provenance["action_trace"]["sha256"]:
        raise ValueError("Baseline action trace digest changed")
    source = ROOT / ".runtimes/sources/openpi-source"
    verify_checkout(source, OPENPI_REVISION)
    verify_checkout(ROOT / ".runtimes/sources/libero-source", LIBERO_REVISION)
    specification = read_json(ROOT / "config/runtime-specs/policy-pi05/source.json")
    for name, digest in specification["files_sha256"].items():
        if sha256(source / name) != digest:
            raise ValueError("Frozen official source changed: " + name)
    installation = read_json(ROOT / ".models/pi05-libero/installation.json")
    if installation["source_revision"] != OPENPI_REVISION or installation["algorithm"] != "pi05-libero":
        raise ValueError("Checkpoint is not the frozen official pi05 release")
    weights = canonical_digest(sorted(installation["files"], key=lambda item: item["path"]))
    if weights != provenance["weights_sha256"]:
        raise ValueError("Baseline and reference checkpoint identities differ")
    checkpoint = ROOT / ".models/pi05-libero"
    for item in installation["files"]:
        path = checkpoint / item["path"]
        if path.is_symlink() or not path.resolve().is_relative_to(checkpoint.resolve()) or path.stat().st_size != item["size_bytes"]:
            raise ValueError("Missing or changed checkpoint object: " + item["path"])
        if verify_weight_bytes and sha256(path) != item["sha256"]:
            raise ValueError("Checkpoint digest changed: " + item["path"])
    return {"baseline_run": baseline_dir.name, "baseline_result_sha256": sha256(baseline_dir / "result.json"),
            "baseline_trace_sha256": sha256(trace_path), "baseline_steps": episode["steps"],
            "model_id": provenance["model_id"], "model_manifest_sha256": provenance["model_manifest_sha256"],
            "evaluation_protocol_sha256": canonical_digest(protocol),
            "openpi_revision": OPENPI_REVISION, "libero_revision": LIBERO_REVISION,
            "official_example_sha256": sha256(source / "examples/libero/main.py"),
            "weights_sha256": weights, "checkpoint_bytes_verified": verify_weight_bytes,
            "protocol": required, "policy_seed": 42, "prediction_horizon": 10, "execution_horizon": 5}


def verify_comparison_identity(baseline_dir, baseline_result, reference_summary):
    """Bind numerical comparison to the exact baseline frozen before the run.

    Older QA records already bind the complete result bytes, including its model
    manifest and full protocol. New records additionally expose those identities
    as individual fields; absence of optional duplicate fields does not weaken
    the mandatory complete-result SHA binding.
    """
    baseline_dir = Path(baseline_dir)
    identity = reference_summary.get("identity")
    if not isinstance(identity, dict):
        raise ValueError("Reference has no frozen baseline identity")
    provenance = baseline_result["provenance"]
    required = {"baseline_run": baseline_dir.name,
                "baseline_result_sha256": sha256(baseline_dir / "result.json"),
                "baseline_trace_sha256": sha256(baseline_dir / "policy-actions.jsonl"),
                "weights_sha256": provenance["weights_sha256"]}
    for field, actual in required.items():
        if identity.get(field) != actual:
            raise ValueError("Reference baseline identity mismatch: " + field)
    protocol = identity.get("protocol")
    if not isinstance(protocol, dict) or not protocol or any(
            provenance["evaluation_protocol"].get(key) != value for key, value in protocol.items()):
        raise ValueError("Reference baseline identity mismatch: protocol")
    optional = {"model_id": provenance["model_id"],
                "model_manifest_sha256": provenance["model_manifest_sha256"],
                "evaluation_protocol_sha256": canonical_digest(provenance["evaluation_protocol"])}
    for field, actual in optional.items():
        if field in identity and identity[field] != actual:
            raise ValueError("Reference baseline identity mismatch: " + field)
    return {**required, **optional, "binding": "complete-result-and-trace-sha256"}


def write_packet(stream, metadata, arrays=None):
    import numpy as np
    values = dict(arrays or {})
    if "__qa_metadata__" in values or any(np.asarray(value).dtype.hasobject for value in values.values()):
        raise ValueError("Object arrays and reserved metadata keys are forbidden")
    values["__qa_metadata__"] = np.frombuffer(json.dumps(metadata, allow_nan=False).encode(), dtype=np.uint8)
    data = io.BytesIO()
    np.savez(data, **values)
    payload = data.getvalue()
    if len(payload) > MAX_PACKET:
        raise ValueError("QA packet exceeds 4 MiB")
    packet = memoryview(struct.pack("!Q", len(payload)) + payload)
    while packet:
        written = stream.write(packet)
        if not written:
            raise BrokenPipeError("QA policy pipe stopped accepting data")
        packet = packet[written:]
    stream.flush()


def read_packet(stream, timeout=None):
    import numpy as np
    deadline = time.monotonic() + timeout if timeout is not None else None
    def exact(size):
        chunks = bytearray()
        while len(chunks) < size:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([stream.fileno()], [], [], remaining)[0]:
                    raise TimeoutError("QA policy pipe exceeded its bounded wait")
            chunk = stream.read(size - len(chunks))
            if not chunk:
                raise EOFError("QA policy pipe closed")
            chunks.extend(chunk)
        return bytes(chunks)
    length = struct.unpack("!Q", exact(8))[0]
    if not 0 < length <= MAX_PACKET:
        raise ValueError("Invalid QA packet length")
    with np.load(io.BytesIO(exact(length)), allow_pickle=False) as stored:
        meta = stored["__qa_metadata__"]
        if meta.dtype != np.uint8 or meta.ndim != 1 or meta.size > 65536:
            raise ValueError("Malformed QA metadata")
        return json.loads(meta.tobytes()), {name: np.array(stored[name], copy=True) for name in stored.files if name != "__qa_metadata__"}


def compare_traces(expected, actual, *, expected_warmup, actual_warmup, action_atol=1e-6, state_atol=1e-8):
    """Report all differences; a matching outcome alone is never parity."""
    if action_atol < 0 or state_atol < 0 or not math.isfinite(action_atol + state_atol):
        raise ValueError("Invalid comparison tolerance")
    differences = []
    maxima = {"action": 0., "state_after": 0., "reward": 0., "simulation_time_seconds": 0.}
    exact = len(expected) == len(actual) and expected_warmup == actual_warmup
    if len(expected) != len(actual):
        differences.append({"field": "trace_length", "expected": len(expected), "actual": len(actual)})
    if expected_warmup != actual_warmup:
        differences.append({"field": "state_after_warmup_sha256", "expected": expected_warmup, "actual": actual_warmup})
    for index, (left, right) in enumerate(zip(expected, actual), 1):
        for key in ("step", "native_done", "native_success", "chunk_offset", "prediction_horizon", "execution_horizon"):
            if left[key] != right[key]:
                exact = False
                differences.append({"step": index, "field": key, "expected": left[key], "actual": right[key]})
        for key, tolerance, length in (("action", action_atol, 7), ("state_after", state_atol, 9),
                                      ("reward", 0., 1), ("simulation_time_seconds", 1e-9, 1)):
            lvals, rvals = (left[key], right[key]) if length > 1 else ([left[key]], [right[key]])
            if len(lvals) != length or len(rvals) != length:
                raise ValueError("Invalid trace field shape: " + key)
            if not all(math.isfinite(value) for value in [*lvals, *rvals]):
                raise ValueError("Nonfinite trace field: " + key)
            delta = max(abs(a - b) for a, b in zip(lvals, rvals))
            maxima[key] = max(maxima[key], delta)
            exact = exact and delta == 0
            if delta > tolerance:
                differences.append({"step": index, "field": key, "max_absolute_difference": delta,
                                    "expected": lvals, "actual": rvals})
    return {"within_tolerance": not differences, "exact_numeric_equal": exact,
            "expected_steps": len(expected), "reference_steps": len(actual),
            "rtol": 0., "action_atol": action_atol, "state_atol": state_atol,
            "reward_atol": 0., "time_atol": 1e-9, "max_absolute_differences": maxima,
            "first_difference": differences[0] if differences else None, "differences": differences}
