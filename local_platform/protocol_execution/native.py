"""Native LIBERO execution provenance without changing the established adapters."""
from __future__ import annotations

import hashlib
import importlib.metadata
from pathlib import Path
import platform
import sys

from local_platform.evaluation_protocols.catalog import digest

ROOT = Path(__file__).resolve().parents[2]


def file_hash(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def runtime_identity(source_path=None):
    """Probe in the selected environment; does not import a simulator or model."""
    from local_platform.runners.libero import source_identity
    paths = [Path(__file__), Path(__file__).with_name("worker.py"), Path(__file__).with_name("contract.py")]
    paths += [ROOT / "local_platform" / name for name in (
        "benchmarks/libero.py", "benchmarks/base.py", "runners/libero.py", "runners/robocasa.py",
        "policy_client.py", "evaluation_limits.py", "vla/checkpoint_bridge.py", "vla/profile.py",
        "rpc/policy_pb2.py", "rpc/policy_pb2_grpc.py", "rpc/policy_v2_pb2.py", "rpc/policy_v2_pb2_grpc.py")]
    for folder, pattern in (("local_platform/integration", "*.py"), ("local_platform/evaluation_protocols", "*.py"),
                            ("config/runtime-specs/libero", "*.json"), ("config/evaluation-protocols", "*.json")):
        paths += sorted((ROOT / folder).rglob(pattern))
    versions = {d.metadata["Name"].lower(): d.version for d in importlib.metadata.distributions()}
    if not {"numpy", "mujoco", "robosuite", "torch", "grpcio", "protobuf", "pillow"}.issubset(versions):
        raise RuntimeError("Native LIBERO environment is missing required installed packages")
    value = {"schema_version": "libero-protocol-execution-runtime.v1", "source_identity": source_identity(source_path),
        "python": sys.executable, "python_version": platform.python_version(),
        "python_executable_sha256": file_hash(Path(sys.executable).resolve()), "versions": versions,
        "sources": {path.relative_to(ROOT).as_posix(): file_hash(path) for path in sorted(set(paths))}}
    return {**value, "sha256": digest(value)}


def check_task_files(configuration, source):
    """Check frozen bytes before the upstream pickle loader can read saved states."""
    from local_platform.runners.libero import resolve_task
    entry = resolve_task(configuration["task_id"])
    if (configuration["native_index"] != entry["native_index"]
            or configuration["task_order_index"] != entry["task_order_index"]
            or configuration["groups"]["suite"] != entry["suite"]):
        raise ValueError("Frozen task ordering differs from the native catalog")
    root = Path(source).resolve()
    for field, native_path, native_hash in (("task_definition", "bddl_file", "bddl_sha256"),
                                         ("initial_states", "init_state_file", "init_state_sha256")):
        reference = configuration[field]
        expected = "libero/libero/" + entry[native_path]
        path = root / expected
        if (reference["path"] != expected or reference["sha256"] != entry[native_hash]
                or not path.resolve().is_relative_to(root) or file_hash(path) != reference["sha256"]):
            raise ValueError(f"Frozen LIBERO {field} bytes differ from the current native input")
    return entry


def create_adapter(case, configuration, integration, protocol, output_dir, identity):
    from local_platform.benchmarks.libero import LiberoAdapter
    source = identity["source_identity"]["source_path"]
    check_task_files(configuration, source)
    spec = {"benchmark": "libero", "task": case["task_id"], "backend": "mujoco", "episodes": 1,
            "max_steps": configuration["max_steps"], "source_path": source}
    adapter = LiberoAdapter(spec, integration, protocol, output_dir)
    try:
        if (adapter.details["source"] != identity["source_identity"]
                or adapter.details["bddl_sha256"] != configuration["task_definition"]["sha256"]
                or adapter.details["init_state_file_sha256"] != case["scenario"]["initial_state_file_sha256"]):
            raise ValueError("Constructed native environment differs from the frozen source/task identity")
        import numpy as np
        state = np.asarray(adapter.initial_states[case["scenario"]["init_state_index"]], dtype="<f8")
        if state.ndim != 1 or not state.size or not np.isfinite(state).all():
            raise ValueError("Saved native initial-state vector is malformed")
        adapter.frozen_reference_state_sha256 = hashlib.sha256(state.tobytes()).hexdigest()
        # The stable adapter combines native done with BDDL success. Preserve the
        # separate raw native termination signal without changing that adapter.
        native_step = adapter.env.step
        adapter.last_native_transition = {"done": False}
        def observed_step(action):
            observation, reward, done, info = native_step(action)
            adapter.last_native_transition = {"done": bool(done)}
            return observation, reward, done, info
        adapter.env.step = observed_step
        return adapter
    except BaseException:
        adapter.close()
        raise
