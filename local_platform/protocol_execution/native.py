"""Native LIBERO execution provenance without changing the established adapters."""
from __future__ import annotations

import hashlib
import importlib.metadata
from pathlib import Path
import platform
import random
import sys

from local_platform.benchmarks.libero import LiberoAdapter
from local_platform.evaluation_protocols.catalog import digest
from .contract import REFERENCE_PROFILE, BENCHMARK_PROFILE, REFERENCE_SOURCE_FILES

ROOT = Path(__file__).resolve().parents[2]


def full_state_snapshot(state):
    import numpy as np
    vector = np.asarray(state, dtype="<f8")
    if vector.ndim != 1 or not 0 < vector.size <= 16384 or not np.isfinite(vector).all():
        raise ValueError("Native full simulation state is malformed")
    return {"dtype": "<f8", "shape": list(vector.shape),
            "sha256": hashlib.sha256(vector.tobytes()).hexdigest(), "values": vector.tolist()}


class ReferenceLiberoAdapter(LiberoAdapter):
    """Pinned reference waits use native zero commands, including the gripper.

    The existing platform adapter retains its ten open-gripper wait steps.
    Observation refresh follows metric.py's wait loop before the first policy call.
    """

    def reset(self, seed, episode):
        import numpy as np
        import torch
        index = self.protocol["initial_state_indices"][episode]
        state = np.asarray(self.initial_states[index], dtype="<f8")
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        self.env.seed(seed)
        self.env.reset()
        self.obs = self.env.set_init_state(state.copy())
        restored_state = full_state_snapshot(self.env.sim.get_state().flatten())
        if restored_state["sha256"] != hashlib.sha256(state.tobytes()).hexdigest():
            raise ValueError("Native full state readback differs from the selected reference state")
        self.robot = self.env.env.robots[0]
        self.arm = self.robot.controller
        if not self.arm.use_delta or not self.arm.use_ori or self.arm.control_dim != 6:
            raise ValueError("Native LIBERO controller must use six-dimensional delta pose control")
        if self.protocol["warmup_steps"] != 5 or self.protocol["warmup_action"] != [0.] * 7:
            raise ValueError("Reference LIBERO requires five native zero-action warmup steps")
        before = float(self.env.sim.data.time)
        for _ in range(5):
            self.obs, _, _, _ = self.env.step(np.zeros(7, dtype=np.float64))
        self.time_origin = float(self.env.sim.data.time)
        self.steps = 0
        self.episode_metadata = {"init_state_index": index,
            "reference_state_sha256": hashlib.sha256(state.tobytes()).hexdigest(),
            "warmup_control_steps": 5, "warmup_simulation_time_seconds": self.time_origin - before,
            "success_after_warmup": bool(self.env.check_success()), "restored_full_state": restored_state,
            "initial_full_state": full_state_snapshot(self.env.sim.get_state().flatten())}
        return self.observation()


class BenchmarkLiberoAdapter(ReferenceLiberoAdapter):
    """metric.py's serial task environment; the caller owns its RNG lifetime."""
    camera_size = 128
    benchmark_defaults = True

    def reset(self, seed, episode):
        import numpy as np
        index = self.protocol["initial_state_indices"][episode]
        state = np.asarray(self.initial_states[index], dtype="<f8")
        # No env.seed / global reseeding here: metric.py reuses the environment
        # across resets, including randomness consumed while reconstructing it.
        self.env.reset()
        self.obs = self.env.set_init_state(state.copy())
        restored = full_state_snapshot(self.env.sim.get_state().flatten())
        if restored["sha256"] != hashlib.sha256(state.tobytes()).hexdigest():
            raise ValueError("Native state restoration differs from benchmark initial state")
        self.robot, self.arm = self.env.env.robots[0], self.env.env.robots[0].controller
        before = float(self.env.sim.data.time)
        for _ in range(5):
            self.obs, _, _, _ = self.env.step(np.zeros(7))
        self.time_origin, self.steps = float(self.env.sim.data.time), 0
        self.episode_metadata = {"init_state_index": index, "reference_state_sha256": restored["sha256"],
            "warmup_control_steps": 5, "warmup_simulation_time_seconds": self.time_origin - before,
            "success_after_warmup": bool(self.env.check_success()), "restored_full_state": restored,
            "initial_full_state": full_state_snapshot(self.env.sim.get_state().flatten()),
            "environment_lifecycle": "persistent_task_session", "native_camera_size": 128}
        return self.observation()

    def step(self, semantic_action):
        import numpy as np
        from local_platform.benchmarks.base import NativeStep
        from local_platform.vla.checkpoint_bridge import SOURCE_ACTION_PROFILE
        source = semantic_action.get("source", {})
        action = np.asarray(source.get("values"), dtype=np.float32)
        if source.get("profile") != SOURCE_ACTION_PROFILE or action.shape != (7,) or not np.isfinite(action).all():
            raise ValueError("Benchmark execution requires the model's native seven-dimensional command")
        # Preserve continuous gripper values and avoid physical-unit round trips.
        self.obs, reward, done, info = self.env.step(action)
        self.steps += 1
        elapsed = float(self.env.sim.data.time) - self.time_origin
        return NativeStep(float(reward), bool(done), bool(done), False, action, elapsed,
                          round(elapsed / self.env.env.model_timestep), info)


def file_hash(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def runtime_identity(source_path=None):
    """Probe in the selected environment; does not import a simulator or model."""
    from local_platform.runners.libero import source_identity
    paths = list(Path(__file__).parent.glob("*.py"))
    paths += [ROOT / "local_platform" / name for name in (
        "benchmarks/libero.py", "benchmarks/base.py", "runners/libero.py", "runners/robocasa.py",
        "policy_client.py", "runtime_paths.py", "evaluation_limits.py", "media.py", "media_api.py", "vla/checkpoint_bridge.py", "vla/profile.py",
        "rpc/policy_pb2.py", "rpc/policy_pb2_grpc.py", "rpc/policy_v2_pb2.py", "rpc/policy_v2_pb2_grpc.py")]
    for folder, pattern in (("local_platform/integration", "*.py"), ("local_platform/evaluation_protocols", "*.py"),
                            ("config/runtime-specs/libero", "*.json"), ("config/evaluation-protocols", "*.json")):
        paths += sorted((ROOT / folder).rglob(pattern))
    versions = {d.metadata["Name"].lower(): d.version for d in importlib.metadata.distributions()}
    if not {"numpy", "mujoco", "robosuite", "torch", "grpcio", "protobuf", "pillow"}.issubset(versions):
        raise RuntimeError("Native LIBERO environment is missing required installed packages")
    native_source = source_identity(source_path)
    reference_sources = {relative: file_hash(Path(native_source["source_path"]) / relative)
                         for relative in REFERENCE_SOURCE_FILES}
    if reference_sources != REFERENCE_SOURCE_FILES:
        raise ValueError("Pinned reference evaluator or vector seed implementation bytes differ")
    value = {"schema_version": "libero-protocol-execution-runtime.v1", "source_identity": native_source,
        "reference_sources": reference_sources,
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
    source = identity["source_identity"]["source_path"]
    check_task_files(configuration, source)
    spec = {"benchmark": "libero", "task": case["task_id"], "backend": "mujoco", "episodes": 1,
            "max_steps": configuration["max_steps"], "source_path": source}
    profile = protocol["protocol_execution"]["profile_id"]
    adapter_type = (BenchmarkLiberoAdapter if profile == BENCHMARK_PROFILE else
                    ReferenceLiberoAdapter if profile == REFERENCE_PROFILE else LiberoAdapter)
    adapter = adapter_type(spec, integration, protocol, output_dir)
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
        native_reset = adapter.reset
        adapter.last_native_transition = {"done": False}
        warmup, warmup_origin = None, None
        def observed_step(action):
            nonlocal warmup_origin
            if warmup is not None and warmup_origin is None:
                warmup_origin = float(adapter.env.sim.data.time)
            observation, reward, done, info = native_step(action)
            adapter.last_native_transition = {"done": bool(done)}
            if warmup is not None:
                warmup.append({"step": len(warmup) + 1, "action": np.asarray(action).tolist(),
                    "native_done": bool(done), "simulation_time_seconds": float(adapter.env.sim.data.time) - warmup_origin})
            return observation, reward, done, info
        def observed_reset(seed, episode):
            nonlocal warmup, warmup_origin
            warmup, warmup_origin = [], None
            try:
                observation = native_reset(seed, episode)
                adapter.episode_metadata["warmup_transitions"] = warmup
                return observation
            finally:
                warmup = None
        adapter.env.step = observed_step
        adapter.reset = observed_reset
        return adapter
    except BaseException:
        adapter.close()
        raise
