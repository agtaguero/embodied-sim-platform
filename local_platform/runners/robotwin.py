"""RoboTwin 2.0 native dual-arm task checks with explicit clean/randomized configs."""
from __future__ import annotations

import importlib
import hashlib
import os
from pathlib import Path
import random
import sys

from .robocasa import catalog, require_nvidia_gpu, selected_task, verified_source, versions


def source_identity(source_path=None):
    identity = verified_source("robotwin", source_path)
    source = Path(identity["source_path"])
    checks = {"assets/embodiments": "*.urdf"}
    for relative, pattern in checks.items():
        if not any(p.is_file() and p.stat().st_size > 100 for p in (source / relative).rglob(pattern)):
            raise RuntimeError(f"Missing RoboTwin runtime assets: {source / relative}; run scripts/setup/setup_robotwin.sh assets")
    stamp = source / "assets/embodiments.zip.revision"
    if not stamp.is_file() or stamp.read_text().strip() != "3dc3b798668feb99ac61cc9086d84cbcc3d79186":
        raise RuntimeError("RoboTwin embodiments must come from the complete SHA256-verified official archive; run scripts/setup/setup_robotwin.sh assets")
    default_robot = source / "assets/embodiments/aloha-agilex"
    for relative in ("config.yml", "urdf/arx5_description_isaac.urdf", "srdf/arx5_description_isaac.srdf",
                     "curobo_left.yml", "curobo_right.yml", "collision_aloha_left.yml", "collision_aloha_right.yml"):
        path = default_robot / relative
        if not path.is_file() or path.stat().st_size < 100:
            raise RuntimeError(f"Missing default RoboTwin embodiment configuration {relative}; run scripts/setup/setup_robotwin.sh geometry")
    for arm in ("left", "right"):
        template = default_robot / f"curobo_{arm}_tmp.yml"
        expected = template.read_text().replace("${ASSETS_PATH}", str(source)).replace("$ASSETS_PATH", str(source))
        if (default_robot / f"curobo_{arm}.yml").read_text() != expected:
            raise RuntimeError("RoboTwin generated cuRobo paths differ from official templates; run scripts/setup/setup_robotwin.sh geometry")
    metadata = {"objects/objaverse/list.json": "9c33b70f6e91788033d6cc3e1d58fe0ad09ced472679440083b31513f9c4bc6f",
                "objects/same.json": "3bcaa1618ff9d0b50478dd22183f77ca3557d9d5406442b17e39337e68cb5edd"}
    for relative, checksum in metadata.items():
        path = source / "assets" / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise RuntimeError(f"Missing official RoboTwin import metadata {relative}; run scripts/setup/setup_robotwin.sh assets")
    identity["assets"] = {"revision": "3dc3b798668feb99ac61cc9086d84cbcc3d79186",
                          "embodiments_archive_verified": True, "import_metadata_sha256": metadata}
    return identity


def asset_reason(source, task, kind):
    if kind not in {"clean", "randomized"}:
        return "robotwin_task_config must be clean or randomized"
    # The five native box-only tasks need no object meshes in clean mode.
    required = (["objects"] if task.get("requires_object_assets", True) or kind == "randomized" else [])
    if kind == "randomized":
        required.append("background_texture")
    for name in required:
        stamp = source / "assets" / (name + ".zip.revision")
        if not stamp.is_file() or stamp.read_text().strip() != "3dc3b798668feb99ac61cc9086d84cbcc3d79186":
            return f"Missing verified complete {name} archive for {kind}; run scripts/setup/setup_robotwin.sh assets"
        if not (source / "assets" / name).is_dir():
            return f"Missing extracted {name} assets for {kind}"
    return ""


def _activate(source):
    cache = Path(os.environ.get("SIM_PLATFORM_ROBOTWIN_CACHE", Path(__file__).resolve().parents[2] / ".cache/robotwin"))
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("TORCH_EXTENSIONS_DIR", str(cache / "torch-extensions"))
    os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", str(cache / "torch-inductor"))
    os.environ.setdefault("NUMBA_CACHE_DIR", str(cache / "numba"))
    os.environ.setdefault("MPLCONFIGDIR", str(cache / "matplotlib"))
    import warp
    warp.config.kernel_cache_dir = str(cache / "warp")
    sys.path.insert(0, str(source))
    # The native package eagerly reads object catalogs relative to cwd during
    # import, even for clean tasks built entirely from geometric primitives.
    previous = Path.cwd()
    try:
        os.chdir(source)
        import envs
    finally:
        os.chdir(previous)
    if Path(envs.__file__).resolve() != source / "envs/__init__.py":
        raise RuntimeError("Imported RoboTwin envs differs from the pinned checkout")
    return envs


def _native_class(source, native_id):
    previous = Path.cwd()
    try:
        os.chdir(source)
        return getattr(importlib.import_module(f"envs.{native_id}"), native_id)
    finally:
        os.chdir(previous)


def runtime_status(python, source_path=None):
    try:
        identity = source_identity(source_path)
        devices = require_nvidia_gpu()
        source = Path(identity["source_path"])
        _activate(source)
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("RoboTwin cuRobo requires a CUDA-enabled PyTorch runtime with a reachable GPU")
        tasks = {}
        for task in catalog("robotwin")["tasks"]:
            try:
                _native_class(source, task["native_id"])
                configs = {kind: {"available": not asset_reason(source, task, kind), "reason": asset_reason(source, task, kind)}
                           for kind in ("clean", "randomized")}
                tasks[task["id"]] = {**configs["clean"], "validation_status": "not_run", "task_config_availability": configs}
            except Exception as exc:
                tasks[task["id"]] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
        return {"reason": "", "tasks": tasks, "source": identity, "gpu_devices": devices, "render_execution_validated": False,
                "validation_scope": "Pinned source, native imports, robot assets, and mode-specific checksum-verified archive completion; not all-task execution validation."}
    except Exception as exc:
        return {"reason": f"{type(exc).__name__}: {exc}", "tasks": {}}


def _configuration(source, spec):
    kind = spec.get("robotwin_task_config", "clean")
    if kind not in {"clean", "randomized"}:
        raise ValueError("robotwin_task_config must be clean or randomized")
    if spec.get("control_mode") not in {None, "qpos"}:
        raise ValueError("RoboTwin environment checks use native absolute qpos control")
    import yaml
    config_dir = source / "env_cfg/task_config"
    args = yaml.safe_load((config_dir / f"demo_{kind}.yml").read_text())
    embodiment = spec.get("robot_id") or args["embodiment"][0]
    registry = yaml.safe_load((config_dir / "_embodiment_config.yml").read_text())
    if embodiment not in registry:
        raise ValueError(f"Unsupported RoboTwin embodiment: {embodiment}")
    robot_path = Path(registry[embodiment]["file_path"])
    robot_path = robot_path if robot_path.is_absolute() else source / robot_path
    robot_config = yaml.safe_load((robot_path / "config.yml").read_text())
    args.update(task_name=spec["task"], task_config=f"demo_{kind}", eval_mode=True,
                render_freq=0, save_data=False, collect_data=False, eval_video_log=False,
                left_robot_file=str(robot_path), right_robot_file=str(robot_path),
                left_embodiment_config=robot_config, right_embodiment_config=robot_config,
                dual_arm_embodied=embodiment == "aloha-agilex", embodiment_dis=0.6)
    args["data_type"].update(qpos=True, endpose=True, rgb=True)
    return args, embodiment


class _CountingScene:
    """Count actual native physics steps for accurate simulation-time video."""
    def __init__(self, scene):
        self.native, self.steps = scene, 0
    def __getattr__(self, name):
        return getattr(self.native, name)
    def step(self):
        result = self.native.step()
        self.steps += 1
        return result


def run(spec, emit, record, *, media=None):
    task = selected_task("robotwin", spec, "sapien")
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    identity = source_identity(spec.get("source_path"))
    source = Path(identity["source_path"])
    reason = asset_reason(source, task, spec.get("robotwin_task_config", "clean"))
    if reason:
        raise RuntimeError(reason)
    _activate(source)
    import numpy as np
    args, robot = _configuration(source, spec)
    native_class = _native_class(source, task["native_id"])
    rendering = media is not None and media.enabled
    episodes, trajectory = [], []
    old_cwd = Path.cwd()
    env = None
    try:
        # Native asset configs contain relative file names; each worker is isolated.
        os.chdir(source)
        for episode in range(spec["episodes"]):
            if env is not None:
                env.close_env(clear_cache=True)
            env = native_class()
            seed = spec["seed"] + episode
            random.seed(seed)
            rng = np.random.default_rng(seed)
            # No expert filtering or silent retry: a failed reset is an explicit failed check.
            env.setup_demo(now_ep_num=episode, seed=seed, is_test=True, **args)
            env.scene = _CountingScene(env.scene)
            env.step_lim = min(spec["max_steps"], task["max_episode_steps"])
            obs = env.get_obs()
            record(trajectory, episode, 0, obs["joint_action"]["vector"])
            if rendering:
                media.start_episode(episode + 1)
            def capture(step):
                simulation_time = env.scene.steps * float(env.scene.get_timestep())
                if rendering and media.should_capture(simulation_time):
                    media.capture(np.asarray(obs["observation"]["head_camera"]["rgb"]), step=step, simulation_time=simulation_time)
            capture(0)
            left_bounds = env._arm_joint_bounds(env.robot.left_arm_joints)
            right_bounds = env._arm_joint_bounds(env.robot.right_arm_joints)
            bounds = np.vstack((left_bounds, [[0, 1]], right_bounds, [[0, 1]]))
            success = False
            for step in range(1, env.step_lim + 1):
                zero = np.zeros(len(bounds))
                if spec["policy"] == "zero" and (np.any(zero < bounds[:, 0]) or np.any(zero > bounds[:, 1])):
                    raise ValueError(f"Literal zero qpos is outside native joint limits for {robot}; use random environment check instead")
                action = rng.uniform(bounds[:, 0], bounds[:, 1]) if spec["policy"] == "random" else zero
                env.take_action(action, action_type="qpos")
                obs = env.get_obs()
                success = bool(env.eval_success) or bool(env.check_success())
                record(trajectory, episode, step, obs["joint_action"]["vector"])
                capture(step)
                if step % max(1, env.step_lim // 20) == 0 or success:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step,
                         max_steps=env.step_lim, progress=(episode + step / env.step_lim) / spec["episodes"])
                if success:
                    break
            if env.scene.steps <= 0:
                raise RuntimeError("RoboTwin accepted no physical simulation steps; the environment check did not run")
            item = {"episode": episode + 1, "seed": seed, "reward": 0.0, "reward_available": False,
                    "steps": step, "success": success, "terminated": success,
                    "truncated": not success and step >= env.step_lim, "physics_steps": env.scene.steps}
            episodes.append(item)
            emit("episode", **item)
            if rendering:
                media.end_episode()
    finally:
        try:
            if env is not None:
                env.close_env(clear_cache=True)
        finally:
            os.chdir(old_cwd)
    return episodes, trajectory, versions("sapien", "mplib", "nvidia-curobo", "torch", "numpy"), {
        "source": identity, "robot": robot, "task_config": spec.get("robotwin_task_config", "clean"),
        "action_type": "absolute_qpos", "reward_available": False,
        "success_definition": "Native eval_success/check_success; random/zero environment check without expert seed filtering.",
        "eligible_for_comparison": False, "official_horizon": task["max_episode_steps"]}
