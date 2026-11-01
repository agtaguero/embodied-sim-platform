"""Exact saved-instance Panda expert execution with measured RGB transitions.

The controller and snapshot identity remain owned by composed_tasks. This new
provider adds recording, immutable resource provenance and generation budgets;
it never initializes an instance or fabricates another seed/candidate.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import math
import os
from pathlib import Path
import re
import time

import numpy as np

from local_platform.composed_tasks import worker as task_worker
from local_platform.composed_tasks.contract import integer, validate_task
from local_platform.composed_tasks.runtime import NativePushRuntime
from local_platform.resources.models import Reference
from local_platform.scene_composition import worker as composition_worker
from .dataset import digest, file_digest, read_episode, safe_path, validate_arrays, write_episode
from .native import CandidateStop
from .provider_registry import code_identity

PROVIDER = "composed_panda_push"
PROFILE = "composed-panda-push-rgb.v1"
MAX_EPISODE_BYTES = 512 * 1024**2
WIDTH = HEIGHT = 128


def runtime_identity():
    value = {"schema_version": "composed-generation-runtime.v1",
             "source_runtime_identity": task_worker.runtime_identity(),
             "provider_code_sha256": code_identity(PROVIDER),
             "profile": PROFILE, "rgb_resolution": [WIDTH, HEIGHT]}
    return {**value, "sha256": digest(value)}


def _ref(record):
    return Reference.model_validate(composition_worker._ref(record)).model_dump(mode="json")


@contextmanager
def _limits(request):
    """Bound worker memory/CPU without changing its inherited parent lifetime."""
    import resource
    previous = {key: resource.getrlimit(key) for key in (resource.RLIMIT_AS, resource.RLIMIT_CPU)}
    usage = resource.getrusage(resource.RUSAGE_SELF)
    desired = {resource.RLIMIT_AS: 3 * 1024**3 + 3 * min(int(request["max_bytes"]), MAX_EPISODE_BYTES),
               resource.RLIMIT_CPU: math.ceil(usage.ru_utime + usage.ru_stime + 2 * request["max_wall_seconds"] + 10)}
    try:
        for key, limit in desired.items():
            soft, hard = previous[key]
            if soft != resource.RLIM_INFINITY:
                limit = min(limit, soft)
            if hard != resource.RLIM_INFINITY:
                limit = min(limit, hard)
            resource.setrlimit(key, (limit, hard))
        yield
    finally:
        for key, limit in previous.items():
            resource.setrlimit(key, limit)


@contextmanager
def _directory(path):
    original = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(original)


def _inputs(spec):
    binding = spec["resource_binding"]
    if binding.get("identity_sha256") != digest({k: v for k, v in binding.items() if k != "identity_sha256"}):
        raise ValueError("Frozen resource binding identity differs")
    job = spec.get("runtime_job_id")
    if not isinstance(job, str) or not re.fullmatch(r"gen-[A-Za-z0-9_-]{1,100}", job):
        raise ValueError("Composed generation requires a private runtime job lease")
    root = Path(spec["execution"]["resource_inputs_root"])
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("Resource inputs require an absolute private root")
    package = safe_path(root, "request-rgin-" + job + "/files")
    if not package.is_dir():
        raise ValueError("Private job resource inputs are missing")
    files = binding.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("Composed generation requires complete file-backed robot inputs")
    paths = set()
    for item in files:
        path = safe_path(package, item["path"])
        if item["path"] in paths or not path.is_file():
            raise ValueError("Missing or duplicate materialized resource input")
        paths.add(item["path"])
        if path.stat().st_size != item["size_bytes"] or file_digest(path) != item["sha256"]:
            raise ValueError("Materialized resource file differs from the frozen binding")
    actual = {path.relative_to(package).as_posix() for path in package.rglob("*") if path.is_file() or path.is_symlink()}
    if actual != paths:
        raise ValueError("Private resource inputs contain undeclared files")
    instances = binding.get("instances")
    if not isinstance(instances, list) or not instances:
        raise ValueError("Composed generation requires saved instances")
    versions = [entry["instance"]["version_id"] for entry in instances]
    if len(versions) != len(set(versions)):
        raise ValueError("Each saved instance may appear only once in a generation plan")
    return package, binding


def _composition(entry, package):
    instance, task, scene = entry["instance"], entry["task"], entry["scene"]
    if (instance["kind"] != "instance" or task["kind"] != "task" or scene["kind"] != "scene"
            or instance["data"]["task"] != _ref(task) or task["data"]["scene"] != _ref(scene)):
        raise ValueError("Saved instance, task and scene version references differ")
    snapshot = entry["snapshot"]
    config = instance["data"]["static_configuration"]
    if config["native_snapshot"] != snapshot or config["scene"] != _ref(scene):
        raise ValueError("Saved instance snapshot or scene differs from its resource record")
    seed = integer(instance["data"]["seed"], "instance seed", 0, 2**63-1)
    nodes = deepcopy(entry["nodes"])
    for node in nodes:
        source = node["adaptation"] or node["asset"]
        path = node["entrypoint"]
        if path is not None:
            expected = "/".join((source["resource_id"], source["version_id"], source["data"]["entrypoint"]))
            if path != expected:
                raise ValueError("Staged entrypoint differs from its exact resource version")
            node["entrypoint"] = str(safe_path(package, path))
            for item in source["data"]["files"]:
                source_path = safe_path(package, "/".join((source["resource_id"], source["version_id"], item["path"])))
                if source_path.stat().st_size != item["size_bytes"] or file_digest(source_path) != item["sha256"]:
                    raise ValueError("Declared native resource source file differs")
    return {"scene": scene["data"], "nodes": nodes, "seed": seed, "steps": 1, "package_root": str(package)}


class RecordingRuntime(NativePushRuntime):
    """Passive control-state recorder; inherited controller/physics are unchanged."""
    def __init__(self, *args, deadline, max_bytes, **kwargs):
        self.recording, self.renderer = False, None
        self.frames, self.times = [], []
        self.deadline, self.max_bytes, self.recorded_bytes = deadline, max_bytes, 0
        super().__init__(*args, **kwargs)

    def _budget(self):
        if time.monotonic() >= self.deadline:
            raise CandidateStop("wall_time_budget")

    def _step(self, count):
        self._budget()
        return super()._step(count)

    def start_recording(self):
        self._budget()
        # One renderer/context is reused for every frame of this candidate.
        self.renderer = self.mj.Renderer(self.model, height=HEIGHT, width=WIDTH)
        if self.model.ncam:
            self.camera = 0
        else:
            self.camera = self.mj.MjvCamera()
            self.mj.mjv_defaultCamera(self.camera)
            self.camera.lookat[:] = [.35, 0., .2]
            self.camera.distance, self.camera.azimuth, self.camera.elevation = 1.8, 135., -30.
        self.recording = True
        self.observation()

    def observation(self):
        obs = super().observation()
        if not self.recording:
            return obs
        self._budget()
        state = np.empty(self.state_count, dtype=np.float64)
        self.mj.mj_getState(self.model, self.data, state, self.state_spec)
        frame = {
            "obs__joint_position_rad": np.asarray(obs["joint_positions"], dtype=np.float64),
            "obs__joint_velocity_rad_s": np.asarray(obs["joint_velocities"], dtype=np.float64),
            "obs__tcp_position_m": np.asarray(obs["tcp_position_m"], dtype=np.float64),
            "state__object_position_m": np.asarray(obs["object_position_m"], dtype=np.float64),
            "state__object_quaternion_wxyz": np.asarray(obs["object_quaternion"], dtype=np.float64),
            "state__object_linear_velocity_m_s": np.asarray(obs["object_linear_velocity_m_s"], dtype=np.float64),
            "state__object_angular_velocity_rad_s": np.asarray(obs["object_angular_velocity_rad_s"], dtype=np.float64),
            "state__goal_position_m": np.asarray(obs["goal_position_m"], dtype=np.float64),
            "state__contacts": np.asarray([obs["contacts"]["robot_object"], obs["contacts"]["object_supported"]], dtype=np.bool_),
            "state__mujoco_integration": state,
        }
        # Account RGB and final command/flags before allocating another frame.
        amount = sum(value.nbytes for value in frame.values()) + WIDTH * HEIGHT * 3 + 8
        if self.frames:
            amount += (7 + 3 + self.model.nu) * 8 + 6
        if self.recorded_bytes + amount > self.max_bytes:
            raise CandidateStop("byte_budget")
        self.renderer.update_scene(self.data, camera=self.camera)
        rgb = self.renderer.render()
        if rgb.dtype != np.uint8 or rgb.shape != (HEIGHT, WIDTH, 3):
            raise ValueError("Native renderer did not return the required RGB frame")
        frame["obs__rgb_overview"] = rgb.copy()
        self.frames.append(frame)
        self.times.append(float(self.data.time))
        self.recorded_bytes += amount
        return obs

    def close(self):
        self.recording = False
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None


def restore_runtime(entry, package, identity, *, deadline, max_bytes):
    """Match composed_tasks.worker.execute assembly exactly, then restore only."""
    import mujoco as mj
    composition = _composition(entry, package)
    task = entry["task"]
    task_data = validate_task(task["data"], composition["scene"])
    robot = next(node for node in composition["nodes"] if node["node_id"] == task_data["robot_node_id"])
    if robot["entrypoint"] is None or robot["asset"]["data"]["asset_type"] != "robot":
        raise ValueError("Composed Panda requires an actual file-backed robot asset")
    model, summary = composition_worker._compose(composition, mj, np)
    summary["source_composed_model_identity_sha256"] = summary["model_identity_sha256"]
    summary["task_native_option_overrides"] = {"integrator": {"composition": int(model.opt.integrator), "task": "implicitfast"}}
    model.opt.integrator = mj.mjtIntegrator.mjINT_IMPLICITFAST
    summary["model_identity_sha256"] = digest({"composition": summary["source_composed_model_identity_sha256"],
        "task_native_option_overrides": summary["task_native_option_overrides"]})
    runtime = RecordingRuntime(mj, np, model, summary, {**task, "data": task_data}, identity,
                               deadline=deadline, max_bytes=max_bytes)
    runtime.task_identity = digest(task)
    runtime.restore(entry["snapshot"])
    return runtime


def _arrays(runtime, result):
    trajectory, frames = result["trajectory"], runtime.frames
    steps = len(trajectory)
    if not steps or len(frames) != steps + 1:
        raise ValueError("Native recorder did not capture exactly T+1 frames")
    values = {key: np.stack([frame[key] for frame in frames]) for key in frames[0]}
    values["command__joint_position_target_rad"] = np.asarray([row["command"]["joint_position_targets"] for row in trajectory], dtype=np.float64)
    values["command__tcp_target_world_m"] = np.asarray([row["command"]["tcp_target_m"] for row in trajectory], dtype=np.float64)
    controls = np.empty((steps, runtime.model.nu), dtype=np.float64)
    controls[:, runtime.actuators] = values["command__joint_position_target_rad"]
    for index, value in runtime.auxiliary.items():
        controls[:, index] = value
    values["command__actuator_controls"] = controls
    values["rewards"] = np.zeros(steps, dtype=np.float32)
    values["rewards"][-1] = float(result["success"])
    values["terminated"] = np.zeros(steps, dtype=np.bool_)
    values["truncated"] = np.zeros(steps, dtype=np.bool_)
    values["terminated"][-1], values["truncated"][-1] = result["success"], not result["success"]
    values["sim_time_ns"] = np.asarray([round((value-runtime.times[0])*1e9) for value in runtime.times], dtype=np.int64)
    if not np.array_equal(values["state__mujoco_integration"][0], np.asarray(runtime.restored_snapshot["values"])):
        raise ValueError("Recorded initial state differs from the saved integration snapshot")
    validate_arrays(values, runtime.max_bytes)
    return values


def _profile(runtime, rendering):
    return {"id": PROFILE, "benchmark_id": "custom", "backend_id": "mujoco", "robot_id": "panda",
        "control_mode": "joint_position", "control_period_seconds": runtime.dt,
        "control_frequency_hz": 1/runtime.dt, "physics_frequency_hz": 1/float(runtime.model.opt.timestep),
        "control_substeps": runtime.p["control_substeps"], "observation_mode": "rgb+proprioception",
        "camera_resolution": [WIDTH, HEIGHT], "rendering": {**rendering, "width": WIDTH, "height": HEIGHT},
        "observation_fields": {"joint_position_rad": {"units": "rad", "joint_order": runtime.p["joint_names"]},
            "joint_velocity_rad_s": {"units": "rad/s", "joint_order": runtime.p["joint_names"]},
            "tcp_position_m": {"units": "m", "frame": "world", "measurement": "native body transform plus TCP offset"},
            "rgb_overview": {"dtype": "uint8", "layout": "HWC", "channels": "RGB", "origin": "top-left",
                             "native_frames": "one actual render for every control state including initial and terminal"}},
        "command_fields": {"joint_position_target_rad": {"units": "rad", "joint_order": runtime.p["joint_names"]},
            "tcp_target_world_m": {"units": "m", "frame": "world", "semantics": "IK requested TCP target"},
            "actuator_controls": {"order": "compiled MuJoCo actuator IDs", "arm_actuator_ids": runtime.actuators,
                "arm_units": "rad", "auxiliary": runtime.p["auxiliary_controls"],
                "auxiliary_units": "source actuator ctrlrange units; e.g. Panda actuator8 0..255 gripper command"}},
        "state_fields_scope": "privileged object/goal poses, velocities, contacts and complete mjSTATE_INTEGRATION; excluded from policy observations",
        "state_fields": {"object_position_m": {"units": "m", "frame": "world"},
                         "goal_position_m": {"units": "m", "frame": "world"},
                         "object_linear_velocity_m_s": {"units": "m/s", "frame": "world"},
                         "object_angular_velocity_rad_s": {"units": "rad/s", "frame": "local body"},
                         "object_quaternion_wxyz": {"order": "wxyz", "frame": "world"},
                         "contacts": {"order": ["robot_object", "object_supported"], "dtype": "bool"},
                         "mujoco_integration": {"spec": "mjSTATE_INTEGRATION", "count": runtime.state_count,
                                                "units": "native MuJoCo mixed integration-state units"}},
        "world_frame": "right_handed_z_up", "state_synchronization": "original native forward after each physics substep; render never advances physics",
        "timing": "T+1 measured frames; command[t] yields frame[t+1]; sim_time_ns int64 relative to saved-state time",
        "task_reward": None, "native_reward_available": False,
        "reward_definition": "dataset-derived sparse full-predicate success label: zero until terminal success, then one; task declares no native reward",
        "end_condition": "original full predicate, physical contact and support, five consecutive success steps in settle phase"}


def _run_candidate(spec, entry, package, deadline, budget, identity, rendering):
    runtime = None
    try:
        runtime = restore_runtime(entry, package, identity, deadline=deadline, max_bytes=budget)
        runtime.restored_snapshot = entry["snapshot"]
        max_steps = integer(spec["request"]["max_steps"], "generation max_steps", 1, 600)
        max_steps = min(max_steps, entry["task"]["data"]["max_steps"])
        runtime.start_recording()
        result = runtime.trial(max_steps)
        if task_worker.runtime_identity() != identity:
            raise ValueError("Native task runtime changed during generation")
        predicate = result["predicate"]
        if not (result["success"] and all(predicate["checks"].values())
                and predicate["consecutive_success_steps"] >= predicate["required_consecutive_success_steps"]):
            return None, {"reason": "native_task_failure", "termination": result["termination"],
                          "steps": result["control_steps"], "predicate": predicate}
        arrays = _arrays(runtime, result)
        quality = {"accepted": True, "native_success": True, "native_success_definition": "saved task full contact/support/displacement/velocity/height/goal predicate, five consecutive settle steps",
            "complete_episode": True, "finite": True, "steps": result["control_steps"], "predicate": predicate,
            "reward_available": False, "native_reward_available": False, "derived_sparse_success_reward": True,
            "snapshot_restored_exactly": True, "rgb_frames": len(runtime.frames), "rgb_valid": True,
            "render_physics_steps": 0, "array_identity_complete": True}
        provenance = {"provider": PROVIDER, "generation_method": "EXPERT_SCRIPT",
            "resource_binding_identity_sha256": spec["resource_binding"]["identity_sha256"],
            "resource_instance_version_id": entry["instance"]["version_id"],
            "resource_snapshot_sha256": entry["snapshot"]["sha256"],
            "source_family_id": entry["source_family_id"],
            "resource_refs": {kind: _ref(entry[kind]) for kind in ("instance", "task", "scene")},
            "node_resource_refs": [{"node_id": node["node_id"], "asset": _ref(node["asset"]),
                "adaptation": _ref(node["adaptation"]) if node["adaptation"] else None} for node in entry["nodes"]],
            "source_files": spec["resource_binding"]["files"],
            "snapshot": entry["snapshot"], "source_runtime_identity": identity,
            "provider_runtime_identity": spec["execution"]["provider_runtime_identity"],
            "model_identity_sha256": runtime.composition["model_identity_sha256"],
            "task_identity_sha256": runtime.task_identity, "native_bindings": runtime.bindings,
            "initialization": "exact existing mjSTATE_INTEGRATION snapshot; no reset or resampling",
            "dataset_seed": spec["request"]["seed"], "instance_seed_text": str(entry["instance"]["data"]["seed"]),
            "state_forcing_after_initialization": False}
        return (arrays, _profile(runtime, rendering), quality, provenance), None
    finally:
        if runtime is not None:
            runtime.close()


def generate(spec, output_dir, emit):
    """One stable index per saved instance, with rejection/error separation."""
    started = time.monotonic()
    request, execution = spec["request"], spec["execution"]
    deadline = started + request["max_wall_seconds"]
    package, binding = _inputs(spec)
    identity = runtime_identity()
    if (identity != execution.get("provider_runtime_identity")
            or identity["source_runtime_identity"] != execution.get("composed_runtime_identity")
            or identity["source_runtime_identity"] != binding.get("runtime_identity")):
        raise ValueError("Composed provider or source runtime differs from its frozen plan")
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
    os.environ.setdefault("LP_NUM_THREADS", "1")
    os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    mesa = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")
    if mesa.is_file():
        os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", str(mesa))
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    resume = spec.get("resume", {})
    completed = set(resume.get("completed_indices", []))
    accepted = int(resume.get("accepted_episodes", 0))
    if any(type(index) is not int or not 0 <= index < len(binding["instances"]) for index in completed):
        raise ValueError("Resume contains an unknown saved-instance candidate")
    existing = list((output_dir / "episodes").glob("*.json"))
    for path in existing:
        metadata, _ = read_episode(output_dir, "episodes/" + path.name)
        index = metadata["provenance"]["candidate_index"]
        if (index not in completed or metadata["provenance"]["generation_spec_sha256"] != spec["sha256"]
                or metadata["source_family_id"] != binding["instances"][index]["source_family_id"]):
            raise ValueError("Existing output does not belong to a completed frozen instance")
    if len(existing) != accepted:
        raise ValueError("Resume accepted count differs from saved complete episodes")
    used = sum(path.stat().st_size for path in (output_dir / "episodes").glob("*") if path.is_file())
    reports, stopped = [], "instances_exhausted"
    with _limits(request), _directory(package.parent):
        rendering = task_worker._configure_render_device()
        for index, entry in enumerate(binding["instances"]):
            if accepted >= request["target_episodes"]:
                stopped = "target_reached"; break
            if index >= request["max_candidates"]:
                stopped = "candidate_budget"; break
            if index in completed:
                continue
            if time.monotonic() >= deadline:
                stopped = "wall_time_budget"; break
            if used >= request["max_bytes"]:
                stopped = "byte_budget"; break
            candidate_id, seed = f"candidate-{index:06d}", entry["instance"]["data"]["seed"]
            report = {"candidate_id": candidate_id, "index": index, "seed": seed, "seed_text": str(seed),
                      "resource_instance_version_id": entry["instance"]["version_id"], "status": "rejected"}
            emit("progress", **report, accepted_episodes=accepted, target_episodes=request["target_episodes"], max_candidates=request["max_candidates"])
            try:
                budget = min(MAX_EPISODE_BYTES, request["max_bytes"]-used)
                result, failure = _run_candidate(spec, entry, package, deadline, budget,
                                                 identity["source_runtime_identity"], rendering)
                if failure:
                    report.update(failure)
                else:
                    arrays, profile, quality, provenance = result
                    if time.monotonic() >= deadline:
                        raise CandidateStop("wall_time_budget")
                    metadata = {"task_id": spec["recipe"]["task_id"], "profile": profile, "quality": quality,
                        "source_family_id": entry["source_family_id"], "split": request.get("split", "TRAIN"),
                        "provenance": {**provenance, "generation_spec_sha256": spec["sha256"],
                            "recipe_id": spec["recipe"]["id"], "generator_release": spec["recipe"].get("release"),
                            "candidate_id": candidate_id, "candidate_index": index, "seed": seed}}
                    relative = write_episode(output_dir, candidate_id, arrays, metadata, max_bytes=budget)
                    current = sum(path.stat().st_size for path in (output_dir / "episodes").glob("*") if path.is_file())
                    if current > request["max_bytes"]:
                        for suffix in (".json", ".npz"):
                            (output_dir / "episodes" / (candidate_id+suffix)).unlink(missing_ok=True)
                        raise CandidateStop("byte_budget")
                    used, accepted = current, accepted+1
                    report.update(status="accepted", episode_path=relative, quality=quality, steps=len(arrays["rewards"]))
            except CandidateStop as exc:
                report["reason"] = exc.reason
            except Exception as exc:
                report.update(status="error", reason="native_execution_error", error_type=type(exc).__name__, detail=str(exc)[:1000])
            reports.append(report)
            emit("candidate", **report)
            if report.get("reason") in {"wall_time_budget", "byte_budget"}:
                stopped = report["reason"]; break
    if accepted >= request["target_episodes"]:
        stopped = "target_reached"
    return {"candidates": reports, "stopped_reason": stopped, "accepted_episodes": accepted,
            "elapsed_seconds": time.monotonic()-started, "episode_bytes": used}
