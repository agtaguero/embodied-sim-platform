"""Native LIBERO suite smoke tests, pinned source and reference initial states.

Control-plane imports are deliberately standard-library only. The upstream
reference evaluator uses five zero-action settling steps after set_init_state:
https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/lifelong/metric.py
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SOURCE_REVISION = "8f1084e3132a39270c3a13ebe37270a43ece2a01"
SOURCE_REPOSITORY = "https://github.com/Lifelong-Robot-Learning/LIBERO.git"
WARMUP_STEPS = 5
CONTROL_FREQUENCY = 20
SUITE_COUNTS = {"libero_10": 10, "libero_spatial": 10, "libero_object": 10,
                "libero_goal": 10, "libero_90": 90}
_asset_hashes = ContextVar("libero_asset_hashes", default=None)


@contextmanager
def asset_hash_session():
    """Reuse unchanged asset bytes only within one native task invocation."""
    token = _asset_hashes.set({})
    try:
        yield
    finally:
        _asset_hashes.reset(token)


def _asset_hash(path):
    cache = _asset_hashes.get()
    if cache is None:
        return _sha256(path)
    before = path.stat()
    fingerprint = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    entry = cache.get(path)
    value = entry[1] if entry is not None and entry[0] == fingerprint else _sha256(path)
    after = path.stat()
    if fingerprint != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise RuntimeError(f"LIBERO asset changed while verifying: {path}")
    cache[path] = (fingerprint, value)
    return value


def _load_tasks():
    """Load the committed task snapshot without importing the native runtime."""
    manifest = json.loads((ROOT / "config/runtime-specs/libero/tasks.json").read_text())
    if (manifest.get("benchmark_id") != "libero"
            or manifest.get("source", {}).get("repository") != SOURCE_REPOSITORY
            or manifest.get("source", {}).get("revision") != SOURCE_REVISION):
        raise RuntimeError("LIBERO task catalog differs from the pinned source")
    entries = manifest["tasks"]
    seen = set()
    for entry in entries:
        suite, native_id = entry["suite"], entry["native_id"]
        expected_id = native_id if suite == "libero_10" else f"{suite}/{native_id}"
        if (suite not in SUITE_COUNTS or entry["id"] != expected_id or entry["id"] in seen
                or not native_id or "/" in native_id or "\\" in native_id
                or entry["task_order_index"] != 0 or entry["reference_initial_state_count"] != 50
                or entry["bddl_file"] != f"bddl_files/{suite}/{native_id}.bddl"
                or entry["init_state_file"] != f"init_files/{suite}/{native_id}.pruned_init"):
            raise RuntimeError("Malformed or duplicate LIBERO task catalog entry")
        seen.add(entry["id"])
    for suite, count in SUITE_COUNTS.items():
        selected = [entry for entry in entries if entry["suite"] == suite]
        if len(selected) != count or [entry["native_index"] for entry in selected] != list(range(count)):
            raise RuntimeError(f"LIBERO task catalog is incomplete or reordered: {suite}")
    return tuple(entries)


TASK_ENTRIES = _load_tasks()
SUITE_TASK_IDS = {suite: tuple(entry["native_id"] for entry in TASK_ENTRIES if entry["suite"] == suite)
                  for suite in SUITE_COUNTS}
# The original constant remains LIBERO-10-only: existing validated VLA protocols
# depend on it and must not silently acquire permission to evaluate other suites.
TASK_IDS = SUITE_TASK_IDS["libero_10"]
TASKS = [(entry["id"], entry["name"]) for entry in TASK_ENTRIES]
_TASK_BY_ID = {entry["id"]: entry for entry in TASK_ENTRIES}


def resolve_task(task_id):
    """Return a copy of a registered task; only LIBERO-10 retains raw IDs."""
    if not isinstance(task_id, str) or task_id not in _TASK_BY_ID:
        raise ValueError("Unknown registered LIBERO task")
    return dict(_TASK_BY_ID[task_id])


def native_task(benchmark, entry):
    """Select the suite and reject native catalog/asset identity drift."""
    factory = benchmark.get_benchmark_dict().get(entry["suite"])
    if factory is None:
        raise RuntimeError(f"Native LIBERO suite is missing: {entry['suite']}")
    suite = factory(task_order_index=entry["task_order_index"])
    if tuple(suite.get_task_names()) != SUITE_TASK_IDS[entry["suite"]]:
        raise RuntimeError("Native LIBERO task order differs from the frozen catalog")
    index = entry["native_index"]
    task = suite.get_task(index)
    if (task.name != entry["native_id"] or task.problem_folder != entry["suite"]
            or task.bddl_file != f"{entry['native_id']}.bddl"
            or task.init_states_file != f"{entry['native_id']}.pruned_init"
            or not task.language.strip()):
        raise RuntimeError("Native LIBERO task identity or language instruction is invalid")
    return suite, index, task


def task_files(identity, suite, task_index, entry):
    package = Path(identity["source_path"]) / "libero/libero"
    bddl_file = package / entry["bddl_file"]
    init_file = package / entry["init_state_file"]
    if (Path(suite.get_task_bddl_file_path(task_index)).resolve() != bddl_file.resolve()
            or _sha256(bddl_file) != entry["bddl_sha256"]
            or _sha256(init_file) != entry["init_state_sha256"]):
        raise RuntimeError("Native LIBERO task assets differ from the frozen catalog")
    return bddl_file, init_file


def reference_states(suite, task_index, entry):
    # This upstream loader uses pickle. Call only after source_identity verifies
    # the pinned source and complete initial-state tree, and task_files its file.
    states = suite.get_task_init_states(task_index)
    if len(states) != entry["reference_initial_state_count"]:
        raise RuntimeError("Native LIBERO reference state count differs from the frozen catalog")
    return states


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_hash(directory):
    """Hash sorted POSIX relative paths and each file's SHA-256, not timestamps."""
    digest = hashlib.sha256()
    count = total_bytes = 0
    for path in sorted(Path(directory).rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            relative = path.relative_to(directory).as_posix()
            digest.update(relative.encode() + b"\0" + _asset_hash(path).encode() + b"\n")
            count += 1
            total_bytes += path.stat().st_size
    if count == 0:
        raise RuntimeError(f"Missing native LIBERO asset directory: {directory}")
    return {"sha256": digest.hexdigest(), "files": count, "bytes": total_bytes,
            "algorithm": "sha256(sorted relative_path + NUL + file_sha256_hex + LF)"}


def source_identity(source_path=None):
    """Read-only source/asset identity; no native simulator or pickle imports."""
    source = Path(source_path or ROOT / ".runtimes/sources/libero-source").resolve()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True, timeout=30).strip()
    revision = git("rev-parse", "HEAD")
    if revision != SOURCE_REVISION:
        raise RuntimeError(f"LIBERO source revision mismatch: expected {SOURCE_REVISION}, got {revision}")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Pinned LIBERO source has tracked local changes; refusing an unversioned benchmark")
    package = source / "libero/libero"
    identity = {"repository": SOURCE_REPOSITORY, "revision": revision,
                "clone_origin": git("remote", "get-url", "origin"), "source_path": str(source),
                "tracked_source_clean": True, "assets": _tree_hash(package / "assets"),
                "bddl_files": _tree_hash(package / "bddl_files"),
                "init_files": _tree_hash(package / "init_files")}
    expected_path = ROOT / "config/runtime-specs/libero/source.json"
    expected = json.loads(expected_path.read_text())
    for name in ("assets", "bddl_files", "init_files"):
        if name in expected and identity[name]["sha256"] != expected[name]["sha256"]:
            raise RuntimeError(f"LIBERO {name} content does not match the recorded reference assets")
    return identity


def _configure_source(output_dir, source_path):
    source = Path(source_path)
    config_dir = output_dir / "libero-config"
    config_dir.mkdir(parents=True, exist_ok=True)
    datasets = output_dir / "unused-datasets"
    datasets.mkdir(exist_ok=True)
    package = source / "libero/libero"
    # JSON is valid YAML. Pre-create this file before importing upstream LIBERO,
    # whose default first import otherwise prompts and writes ~/.libero.
    config = {"benchmark_root": str(package), "bddl_files": str(package / "bddl_files"),
              "init_states": str(package / "init_files"), "assets": str(package / "assets"),
              "datasets": str(datasets)}
    (config_dir / "config.yaml").write_text(json.dumps(config, indent=2))
    os.environ["LIBERO_CONFIG_PATH"] = str(config_dir)
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("NUMBA_CACHE_DIR", str(output_dir / "numba-cache"))
    os.environ.setdefault("MPLCONFIGDIR", str(output_dir / "matplotlib-config"))
    sys.path.insert(0, str(source))
    return config_dir / "config.yaml"


def run(spec, emit, record, *, media=None, output_dir, source_path=None):
    """Return episodes, trajectory, installed versions and native provenance.

    ``task`` is a registered ID resolved to its suite. ``init_state_index`` defaults to 0
    and remains fixed for every episode; ``seed + episode`` changes the policy
    RNG and reset RNG only. This runner provides random/zero environment checks,
    not a learned-policy LIBERO score or a full reference evaluation sweep.
    """
    entry = resolve_task(spec["task"])
    if spec["backend"] != "mujoco":
        raise ValueError("Expected a registered native LIBERO task and MuJoCo backend")
    if spec["policy"] not in {"random", "zero"}:
        raise ValueError("LIBERO smoke checks support only random and zero actions")
    init_index = spec.get("init_state_index", 0)
    if type(init_index) is not int or not 0 <= init_index < entry["reference_initial_state_count"]:
        raise ValueError("init_state_index must select an official reference state (0–49)")
    identity = source_identity(source_path)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    config_file = _configure_source(output_dir, identity["source_path"])
    import numpy as np
    import torch
    import libero.libero as native_libero
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import ControlEnv, OffScreenRenderEnv

    if Path(native_libero.__file__).resolve().parent != Path(identity["source_path"]) / "libero/libero":
        raise RuntimeError("Imported LIBERO package does not match the verified source checkout")
    if Path(native_libero.config_file).resolve() != config_file:
        raise RuntimeError("LIBERO was imported before the isolated run configuration was installed")
    suite, task_index, task = native_task(benchmark, entry)
    bddl_file, init_file = task_files(identity, suite, task_index, entry)
    init_states = reference_states(suite, task_index, entry)
    initial_state = np.asarray(init_states[init_index], dtype=np.float64)
    if initial_state.ndim != 1 or not np.isfinite(initial_state).all():
        raise RuntimeError("Native LIBERO reference state is malformed or non-finite")
    reference_state_hash = hashlib.sha256(initial_state.astype("<f8").tobytes()).hexdigest()
    rendering = media is not None and media.enabled
    native_class = OffScreenRenderEnv if rendering else ControlEnv
    env = native_class(bddl_file_name=str(bddl_file), robots=["Panda"], controller="OSC_POSE",
        control_freq=CONTROL_FREQUENCY, initialization_noise=None,
        horizon=spec["max_steps"] + WARMUP_STEPS + 1, use_camera_obs=rendering,
        has_offscreen_renderer=rendering, camera_names=["agentview"],
        camera_heights=media.height if rendering else 128,
        camera_widths=media.width if rendering else 128)
    episodes, trajectory = [], []
    def observation_values(obs):
        return np.concatenate((np.asarray(obs["robot0_eef_pos"]), np.asarray(obs["robot0_eef_quat"]),
                               np.asarray(obs["robot0_gripper_qpos"])))
    def capture(obs, step, sim_time):
        if rendering and media.should_capture(sim_time):
            # Same vertical convention conversion as upstream VideoWriter.append_obs.
            media.capture(np.ascontiguousarray(obs["agentview_image"][::-1]), step=step, simulation_time=sim_time)
    try:
        physics_dt = float(env.env.model_timestep)
        low, high = env.env.action_spec
        low, high = np.asarray(low), np.asarray(high)
        if low.shape != (7,) or high.shape != (7,):
            raise RuntimeError("Unexpected native Panda OSC_POSE action dimensions")
        emit("log", level="info", message=f"Native {entry['suite']} task {task_index}: {task.language}; fixed reference init {init_index}; five settling steps excluded from policy metrics")
        for episode in range(spec["episodes"]):
            seed = spec["seed"] + episode
            random.seed(seed)
            np.random.seed(seed)
            torch.manual_seed(seed)
            actions = np.random.default_rng(seed)
            env.seed(seed)
            env.reset()
            obs = env.set_init_state(initial_state.copy())
            before_warmup_time = float(env.sim.data.time)
            for _ in range(WARMUP_STEPS):
                obs, _, _, _ = env.step(np.zeros(7, dtype=np.float64))
            warmup_seconds = float(env.sim.data.time) - before_warmup_time
            if not math.isclose(warmup_seconds, WARMUP_STEPS / CONTROL_FREQUENCY, abs_tol=1e-6):
                raise RuntimeError("Native LIBERO warmup duration does not match its control rate")
            episode_start_time = float(env.sim.data.time)
            warmup_state_hash = hashlib.sha256(np.asarray(env.get_sim_state(), dtype="<f8").tobytes()).hexdigest()
            success = success_after_warmup = bool(env.check_success())
            record(trajectory, episode, 0, observation_values(obs))
            if rendering:
                media.start_episode(episode + 1)
                capture(obs, 0, 0.0)
            reward_sum = 0.0
            terminated = False
            for step in range(1, spec["max_steps"] + 1):
                action = actions.uniform(low, high) if spec["policy"] == "random" else np.zeros(7, dtype=np.float64)
                obs, reward, done, _ = env.step(action)
                reward_sum += float(reward)
                if not math.isfinite(reward_sum):
                    raise RuntimeError("Non-finite native LIBERO reward")
                success = success or bool(env.check_success())
                terminated = bool(done)
                sim_time = float(env.sim.data.time) - episode_start_time
                record(trajectory, episode, step, observation_values(obs))
                capture(obs, step, sim_time)
                if step % max(1, spec["max_steps"] // 20) == 0 or terminated:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step,
                         max_steps=spec["max_steps"], reward=reward_sum,
                         progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if terminated:
                    break
            if not math.isclose(sim_time, step / CONTROL_FREQUENCY, abs_tol=1e-6):
                raise RuntimeError("Native LIBERO physical duration does not match the recorded control steps")
            item = {"episode": episode + 1, "seed": seed, "reward": reward_sum, "steps": step,
                    "success": success, "terminated": terminated, "truncated": not terminated,
                    "init_state_index": init_index, "reference_state_sha256": reference_state_hash,
                    "warmup_control_steps": WARMUP_STEPS, "warmup_simulation_time_seconds": warmup_seconds,
                    "state_after_warmup_sha256": warmup_state_hash,
                    "success_after_warmup": success_after_warmup, "simulation_duration_seconds": sim_time}
            episodes.append(item)
            if rendering:
                media.end_episode()
            emit("episode", **item)
    finally:
        env.close()
    versions = {name: importlib.metadata.version(name) for name in
                ("libero", "robosuite", "mujoco", "numpy", "torch", "bddl", "gym")}
    details = {"suite": entry["suite"], "registered_task_id": entry["id"],
        "task_order_index": entry["task_order_index"], "native_task_index": task_index,
        "native_task_name": task.name, "language_instruction": task.language,
        "init_state_index": init_index, "reference_initial_state_count": len(init_states),
        "reference_state_sha256": reference_state_hash, "source": identity,
        "bddl_file": str(bddl_file), "bddl_sha256": _sha256(bddl_file),
        "init_state_file": str(init_file), "init_state_file_sha256": _sha256(init_file),
        "libero_config_path": str(config_file.parent), "robot": "Panda", "controller": "OSC_POSE",
        "control_frequency_hz": CONTROL_FREQUENCY, "physics_time_step_seconds": physics_dt,
        "warmup_control_steps": WARMUP_STEPS, "warmup_action": [0.0] * 7,
        "initial_state_protocol": "Same requested reference init_state_index for every episode; reset and policy seed = seed + episode.",
        "time_origin": "After five reference zero-action settling steps; warmup is excluded from policy steps, reward and video duration.",
        "trajectory_fields": ["eef_x", "eef_y", "eef_z", "eef_qx", "eef_qy", "eef_qz", "eef_qw", "gripper_qpos_0"],
        "camera": "agentview" if rendering else None, "render_backend": "MuJoCo EGL" if rendering else "none",
        "image_origin_conversion": "vertical flip matching upstream VideoWriter.append_obs" if rendering else None,
        "success_definition": "Native LIBERO BDDL env.check_success; random/zero-action environment check only.",
        "evaluation_protocol": "environment_smoke_test; fixed single reference initial state, not a learned-policy benchmark sweep"}
    return episodes, trajectory, versions, details
