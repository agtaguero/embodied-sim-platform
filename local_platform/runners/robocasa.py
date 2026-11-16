"""Pinned RoboCasa365 native environment checks (not policy benchmark scores)."""
from __future__ import annotations

import importlib.metadata
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from local_platform.runtime_paths import runtime_source
from local_platform.native.environment import allowed_environment

ROOT = Path(__file__).resolve().parents[2]


def catalog(benchmark):
    return json.loads((ROOT / "config/runtime-specs" / benchmark / "tasks.json").read_text())


def verified_source(benchmark, source_path=None):
    manifest = catalog(benchmark)
    source = Path(source_path or runtime_source(ROOT, f"{benchmark}-source")).resolve()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True, stderr=subprocess.PIPE, timeout=30, env=allowed_environment()).strip()
    try:
        revision = git("rev-parse", "HEAD")
        if revision != manifest["source"]["revision"]:
            raise RuntimeError(f"{benchmark} source revision mismatch: {revision}")
        if git("status", "--porcelain", "--untracked-files=no", "--ignore-submodules=untracked"):
            raise RuntimeError(f"{benchmark} pinned source has tracked changes or a mismatched submodule")
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"Missing or unreadable {benchmark} source at {source}; run scripts/setup/setup_{benchmark}.sh") from exc
    return {**manifest["source"], "source_path": str(source), "tracked_source_clean": True}


def versions(*names):
    result = {}
    for name in names:
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


def require_nvidia_gpu():
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                capture_output=True, text=True, timeout=15, env=allowed_environment())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Native rendered benchmark requires an accessible NVIDIA GPU") from exc
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Native rendered benchmark cannot access an NVIDIA GPU")
    return result.stdout.strip().splitlines()


def selected_task(benchmark, spec, backend):
    if spec.get("benchmark") != benchmark or spec.get("backend") != backend:
        raise ValueError(f"Expected native {benchmark} / {backend}")
    if spec.get("policy") not in {"random", "zero"} or spec.get("purpose") == "model_evaluation":
        raise ValueError(f"{benchmark} adapter supports random/zero environment checks only")
    for task in catalog(benchmark)["tasks"]:
        if task["id"] == spec.get("task"):
            return task
    raise ValueError(f"Unregistered {benchmark} task: {spec.get('task')}")


def _activate(source):
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("NUMBA_CACHE_DIR", str(ROOT / ".cache/robocasa/numba"))
    os.environ.setdefault("MPLCONFIGDIR", str(ROOT / ".cache/robocasa/matplotlib"))
    sys.path.insert(0, str(source))
    import robocasa
    if Path(robocasa.__file__).resolve() != source / "robocasa/__init__.py":
        raise RuntimeError("Imported RoboCasa differs from the frozen source")
    return robocasa


def _assets(source):
    """Require real mesh/XML/texture files, not empty downloaded directories."""
    assets = source / "robocasa/models/assets"
    checks = {"textures": ("*.png", "*.jpg"), "fixtures": ("*.obj", "*.glb"),
              "objects/objaverse": ("model.xml",), "objects/aigen_objs": ("model.xml",),
              "objects/lightwheel": ("*.xml",)}
    evidence = {}
    for relative, patterns in checks.items():
        folder = assets / relative
        sample = next((p for pattern in patterns for p in folder.rglob(pattern) if p.is_file() and p.stat().st_size > 0), None)
        if sample is None:
            raise RuntimeError(f"Missing RoboCasa runtime assets: {folder}; run scripts/setup/setup_robocasa.sh assets")
        evidence[relative] = str(sample)
    return evidence


def source_identity(source_path=None):
    identity = verified_source("robocasa", source_path)
    identity["asset_samples"] = _assets(Path(identity["source_path"]))
    return identity


def runtime_status(python, source_path=None):
    try:
        identity = source_identity(source_path)
        devices = require_nvidia_gpu()
        native = _activate(Path(identity["source_path"]))
        registered = set(native.ALL_KITCHEN_ENVIRONMENTS)
        tasks = {t["id"]: {"available": t["native_id"] in registered,
                 "reason": "" if t["native_id"] in registered else "Task absent from native registry",
                 "validation_status": "not_run", "protocol_available": t["protocol_available"]}
                 for t in catalog("robocasa")["tasks"]}
        return {"reason": "", "tasks": tasks, "source": identity, "gpu_devices": devices, "render_execution_validated": False,
                "validation_scope": "Source, native registrations and nonempty asset samples; not full per-task execution acceptance."}
    except Exception as exc:
        return {"reason": f"{type(exc).__name__}: {exc}", "tasks": {}}


def run(spec, emit, record, *, media=None):
    task = selected_task("robocasa", spec, "mujoco")
    if spec.get("control_mode"):
        raise ValueError("RoboCasa uses each native robot's composite controller; control_mode override is unsupported")
    split = spec.get("dataset_split", "target")
    if split not in {"pretrain", "target"}:
        raise ValueError("dataset_split must be pretrain or target")
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('egl')
    identity = source_identity(spec.get("source_path"))
    _activate(Path(identity["source_path"]))
    import numpy as np
    from robocasa.utils.env_utils import create_env

    rendering = media is not None and media.enabled
    robot = spec.get("robot_id") or "PandaOmron"
    camera = "robot0_agentview_left"
    episodes, trajectory = [], []
    env = None
    def observe(obs):
        arrays = [np.asarray(v).ravel() for k, v in obs.items() if "proprio-state" in k]
        if not arrays:
            arrays = [np.asarray(env.sim.data.qpos).ravel()]
        return np.concatenate(arrays)
    def capture(step):
        if rendering and media.should_capture(step / env.control_freq):
            frame = env.sim.render(width=media.width, height=media.height, camera_name=camera)[::-1]
            media.capture(np.ascontiguousarray(frame), step=step, simulation_time=step / env.control_freq)
    try:
        for episode in range(spec["episodes"]):
            if env is not None:
                env.close()
            seed = spec["seed"] + episode
            rng = np.random.default_rng(seed)
            # create_env supplies native layout, object split and controller conventions.
            env = create_env(task["native_id"], robots=robot, seed=seed, split=split,
                             camera_names=[camera], camera_widths=media.width if rendering else 128,
                             camera_heights=media.height if rendering else 128,
                             horizon=spec["max_steps"])
            obs = env.reset()
            if obs is None:
                # Pinned DrinkwareConsolidation.reset opens the cabinet after
                # the base reset but omits its observation return. Read the
                # actual resulting simulator state without resetting again.
                env.sim.forward()
                obs = env._get_observations(force_update=True)
            record(trajectory, episode, 0, observe(obs))
            if rendering:
                media.start_episode(episode + 1)
                capture(0)
            low, high = (np.asarray(a) for a in env.action_spec)
            total, success, done = 0.0, False, False
            for step in range(1, spec["max_steps"] + 1):
                action = rng.uniform(low, high) if spec["policy"] == "random" else np.zeros_like(low)
                obs, reward, done, info = env.step(action)
                total += float(reward)
                if not math.isfinite(total):
                    raise RuntimeError("Non-finite native RoboCasa reward")
                success = success or bool(env._check_success())
                record(trajectory, episode, step, observe(obs))
                capture(step)
                if step % max(1, spec["max_steps"] // 20) == 0 or done:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step,
                         max_steps=spec["max_steps"], progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if done:
                    break
            item = {"episode": episode + 1, "seed": seed, "reward": total, "steps": step,
                    "success": success, "terminated": False, "truncated": step >= spec["max_steps"],
                    "success_at_end": bool(env._check_success())}
            episodes.append(item)
            emit("episode", **item)
            if rendering:
                media.end_episode()
    finally:
        if env is not None:
            env.close()
    return episodes, trajectory, versions("robocasa", "robosuite", "mujoco", "numpy"), {
        "source": identity, "robot": robot, "dataset_split": split, "suite": task["suite"],
        "official_horizon": task["max_episode_steps"] if task["protocol_available"] else None,
        "success_definition": "Native _check_success at any action step; random/zero environment check only.",
        "eligible_for_comparison": False, "protocol_available": task["protocol_available"]}
