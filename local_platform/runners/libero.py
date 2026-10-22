"""Native LIBERO-10 smoke tests, pinned source and fixed reference initial states.

Control-plane imports are deliberately standard-library only. The upstream
reference evaluator uses five zero-action settling steps after set_init_state:
https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/lifelong/metric.py
"""
from __future__ import annotations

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
TASK_IDS = (
    "LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket",
    "LIVING_ROOM_SCENE2_put_both_the_cream_cheese_box_and_the_butter_in_the_basket",
    "KITCHEN_SCENE3_turn_on_the_stove_and_put_the_moka_pot_on_it",
    "KITCHEN_SCENE4_put_the_black_bowl_in_the_bottom_drawer_of_the_cabinet_and_close_it",
    "LIVING_ROOM_SCENE5_put_the_white_mug_on_the_left_plate_and_put_the_yellow_and_white_mug_on_the_right_plate",
    "STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_back_compartment_of_the_caddy",
    "LIVING_ROOM_SCENE6_put_the_white_mug_on_the_plate_and_put_the_chocolate_pudding_to_the_right_of_the_plate",
    "LIVING_ROOM_SCENE1_put_both_the_alphabet_soup_and_the_cream_cheese_box_in_the_basket",
    "KITCHEN_SCENE8_put_both_moka_pots_on_the_stove",
    "KITCHEN_SCENE6_put_the_yellow_and_white_mug_in_the_microwave_and_close_it",
)
TASKS = [(name, f"{index + 1:02d} · {name.replace('_', ' ')}") for index, name in enumerate(TASK_IDS)]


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
            digest.update(relative.encode() + b"\0" + _sha256(path).encode() + b"\n")
            count += 1
            total_bytes += path.stat().st_size
    if count == 0:
        raise RuntimeError(f"Missing native LIBERO asset directory: {directory}")
    return {"sha256": digest.hexdigest(), "files": count, "bytes": total_bytes,
            "algorithm": "sha256(sorted relative_path + NUL + file_sha256_hex + LF)"}


def source_identity(source_path=None):
    """Read-only source/asset identity; no native simulator or pickle imports."""
    source = Path(source_path or ROOT / ".runtimes/libero-source").resolve()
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
    expected_path = ROOT / "runtime-specs/libero/source.json"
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

    ``task`` is an exact upstream task.name. ``init_state_index`` defaults to 0
    and remains fixed for every episode; ``seed + episode`` changes the policy
    RNG and reset RNG only. This runner provides random/zero environment checks,
    not a learned-policy LIBERO score or a full reference evaluation sweep.
    """
    if spec["task"] not in TASK_IDS or spec["backend"] != "mujoco":
        raise ValueError("Expected a registered native LIBERO-10 task and MuJoCo backend")
    if spec["policy"] not in {"random", "zero"}:
        raise ValueError("LIBERO smoke checks support only random and zero actions")
    init_index = spec.get("init_state_index", 0)
    if isinstance(init_index, bool) or not isinstance(init_index, int) or init_index < 0:
        raise ValueError("init_state_index must be a nonnegative integer")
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
    suite = benchmark.get_benchmark_dict()["libero_10"](task_order_index=0)
    if tuple(suite.get_task_names()) != TASK_IDS:
        raise RuntimeError("Native LIBERO-10 task order does not match the frozen task catalog")
    task_index = TASK_IDS.index(spec["task"])
    task = suite.get_task(task_index)
    bddl_file = Path(suite.get_task_bddl_file_path(task_index))
    init_file = Path(identity["source_path"]) / "libero/libero/init_files" / task.problem_folder / task.init_states_file
    # This native loader reads trusted upstream pickle state only after checking
    # the pinned Git source and all reference initialization file hashes above.
    init_states = suite.get_task_init_states(task_index)
    if init_index >= len(init_states):
        raise ValueError(f"init_state_index={init_index} exceeds the {len(init_states)} reference states")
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
        emit("log", level="info", message=f"Native LIBERO-10 task {task_index}: {task.language}; fixed reference init {init_index}; five settling steps excluded from policy metrics")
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
    details = {"suite": "libero_10", "task_order_index": 0, "native_task_index": task_index,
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
