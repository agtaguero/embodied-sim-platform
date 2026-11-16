"""Pinned native Isaac Lab Cartpole task; simulator imports stay inside run().

The PhysX and Newton presets are explicitly authored by upstream for this task.
Recording adds a camera sensor, preserving the task's state observations,
reward, action scale, reset distribution and native termination conditions.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
from local_platform.native.environment import allowed_environment

ROOT = Path(__file__).resolve().parents[2]
SOURCE_REVISION = "4b081ff69eee56bb65137b762f2d265eb92ec36e"
SOURCE_REPOSITORY = "https://github.com/isaac-sim/IsaacLab.git"
TASKS = [("Isaac-Cartpole-Direct", "Cartpole · native direct task")]
BACKEND_PRESETS = {"physx": "isaacsim_physx", "newton": "newton_mjwarp"}


def source_identity():
    """Verify pinned source and cached official assets without native imports."""
    source = ROOT / ".runtimes/sources/isaaclab-source"
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True, timeout=30, env=allowed_environment()).strip()
    if git("rev-parse", "HEAD") != SOURCE_REVISION:
        raise RuntimeError("Isaac Lab source does not match the supported pinned revision")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Isaac Lab source has unversioned tracked modifications")
    manifest = json.loads((ROOT / "config/runtime-specs/isaaclab/source.json").read_text())
    assets = ROOT / ".runtimes/assets/isaaclab"
    for entry in manifest["assets"]:
        path = assets / entry["path"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise RuntimeError(f"Isaac Lab official asset missing or modified: {entry['path']}")
    return {"repository": SOURCE_REPOSITORY, "revision": SOURCE_REVISION,
            "source_path": str(source), "tracked_source_clean": True,
            "assets_root": str(assets), "assets": manifest["assets"]}


def run(spec, emit, record, register_shutdown, *, media=None):
    """Return episodes, trajectory, versions and native provenance.

    Native Kit shutdown is deferred until the worker has persisted result/media.
    This runner only produces environment smoke checks, never model scores.
    """
    if spec["task"] not in {item[0] for item in TASKS}:
        raise ValueError("Unsupported native Isaac Lab task")
    if spec["backend"] not in BACKEND_PRESETS or spec["policy"] not in ("random", "zero"):
        raise ValueError("Unsupported Isaac Lab backend or environment-check policy")
    identity = source_identity()
    versions = {name: importlib.metadata.version(name) for name in (
        "isaacsim", "isaaclab", "isaaclab-tasks", "isaaclab-newton", "isaaclab-physx",
        "newton", "warp-lang", "torch", "gymnasium", "numpy")}
    for name, expected in {"isaacsim": "6.2.0.0", "newton": "1.6.1", "warp-lang": "1.17.0", "torch": "2.11.0"}.items():
        if versions[name] != expected:
            raise RuntimeError(f"Pinned Isaac Lab requires {name}=={expected}; found {versions[name]}")
    os.environ["ISAACSIM_ASSET_ROOT"] = identity["assets_root"]
    os.environ.setdefault("OMNI_KIT_ACCEPT_EULA", "YES")
    import numpy as np
    import torch
    import gymnasium as gym
    import isaaclab
    import isaaclab_tasks  # noqa: F401  # native Gym registrations
    from isaaclab.app import launch_simulation
    from isaaclab_tasks.utils import parse_env_cfg

    if Path(isaaclab.__file__).resolve().parents[3] != Path(identity["source_path"]):
        raise RuntimeError("Imported Isaac Lab package is outside the pinned project source")
    capture = media is not None and media.enabled
    preset = BACKEND_PRESETS[spec["backend"]]
    cfg = parse_env_cfg(spec["task"], device="cuda:0", num_envs=1, overrides=[f"physics={preset}"])
    cfg.seed = spec["seed"]
    cfg.compute_final_obs = True
    if capture:
        from isaaclab.sensors import CameraCfg
        from isaaclab.sim import PinholeCameraCfg
        from isaaclab_physx.renderers import IsaacRtxRendererCfg
        cfg.scene.recording_camera = CameraCfg(
            prim_path="{ENV_REGEX_NS}/RecordingCamera",
            offset=CameraCfg.OffsetCfg(pos=(-5.0, 0.0, 2.0), rot=(0.0, 0.0, 0.0, 1.0), convention="world"),
            spawn=PinholeCameraCfg(focal_length=24.0, focus_distance=400.0,
                                  horizontal_aperture=20.955, clipping_range=(0.1, 20.0)),
            width=media.width, height=media.height, data_types=["rgb"],
            renderer_cfg=IsaacRtxRendererCfg(),
        )
    launcher_args = {"headless": True, "device": "cuda:0", "enable_cameras": capture,
                     "livestream": 0, "visualizer": "none", "multi_gpu": False}
    runtime = launch_simulation(cfg, launcher_args)
    runtime.__enter__()
    env = None
    def shutdown(exit_code=0):
        try:
            if env is not None:
                env.close()
        finally:
            # Mirrors upstream's deprecated AppLauncher adapter, retaining the
            # worker's exit status instead of Kit defaulting failures to zero.
            runtime.__exit__(SystemExit, SystemExit(exit_code), None)
    register_shutdown(shutdown)
    env = gym.make(spec["task"], cfg=cfg)
    native = env.unwrapped
    actual_manager = type(native.sim.physics_manager).__name__
    # Check against native config identity as backend class spelling can change.
    if type(native.cfg.sim.physics).__name__ != ("PhysxCfg" if spec["backend"] == "physx" else "NewtonCfg"):
        raise RuntimeError(f"Native backend differs from requested preset {preset}: {actual_manager}")
    episodes, trajectory = [], []
    emit("log", level="info", message=f"Isaac Lab {SOURCE_REVISION[:12]}: {spec['task']}, {preset}, 1 environment, {native.device}")
    for episode in range(spec["episodes"]):
        seed = spec["seed"] + episode
        observations, _ = env.reset(seed=seed)
        generator = torch.Generator(device=native.device).manual_seed(seed)
        initial_counter = int(native._sim_step_counter)
        initial_calls = native.sim.get_physics_step_count()
        initial_renders = native.sim.render_generation
        captures = 0
        if capture:
            media.start_episode(episode + 1)
        def capture_frame(step):
            nonlocal captures
            seconds = step * native.step_dt
            if not capture or not media.should_capture(seconds):
                return
            before_count = native.sim.get_physics_step_count()
            before_position = native.cartpole.data.joint_pos.torch.clone()
            before_velocity = native.cartpole.data.joint_vel.torch.clone()
            frame = native.scene["recording_camera"].data.output["rgb"].torch[0].cpu().numpy()
            if (before_count != native.sim.get_physics_step_count()
                    or not torch.equal(before_position, native.cartpole.data.joint_pos.torch)
                    or not torch.equal(before_velocity, native.cartpole.data.joint_vel.torch)):
                raise RuntimeError("Native Isaac Lab camera unexpectedly advanced physics")
            if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[-1] not in (3, 4):
                raise RuntimeError(f"Invalid native Isaac Lab RGB shape/dtype: {frame.shape}/{frame.dtype}")
            media.capture(frame[:, :, :3], step=step, simulation_time=seconds)
            captures += 1
        record(trajectory, episode, 0, observations["policy"][0].cpu().numpy())
        capture_frame(0)
        total_reward = 0.0
        terminated = native_truncated = False
        terminal_frame_omitted = False
        with torch.inference_mode():
            for step in range(1, spec["max_steps"] + 1):
                if spec["policy"] == "random":
                    action = 2 * torch.rand(native.action_space.shape, generator=generator, device=native.device) - 1
                else:
                    action = torch.zeros(native.action_space.shape, device=native.device)
                observations, reward, term, trunc, extras = env.step(action)
                terminated, native_truncated = bool(term[0].item()), bool(trunc[0].item())
                total_reward += float(reward[0].item())
                # Native DirectRLEnv uses same-step autoreset. Preserve its final
                # observation and never label the reset image as the terminal one.
                state = extras["final_obs"]["policy"] if terminated or native_truncated else observations["policy"]
                record(trajectory, episode, step, state[0].cpu().numpy())
                if terminated or native_truncated:
                    terminal_frame_omitted = capture
                else:
                    capture_frame(step)
                if step % max(1, spec["max_steps"] // 20) == 0:
                    emit("progress", episode=episode + 1, step=step, max_steps=spec["max_steps"],
                         progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if terminated or native_truncated:
                    break
        physics_steps = int(native._sim_step_counter) - initial_counter
        if physics_steps != step * native.cfg.decimation:
            raise RuntimeError("Native Isaac Lab decimation counter differs from requested action steps")
        item = {"episode": episode + 1, "seed": seed, "reward": total_reward, "steps": step,
                "success": (bool(native_truncated and not terminated) if terminated or native_truncated else None),
                "terminated": terminated, "truncated": bool(native_truncated or step == spec["max_steps"]),
                "native_time_limit_reached": native_truncated,
                "simulation_duration_seconds": step * native.step_dt,
                "physics_steps_observed": physics_steps,
                "physics_manager_step_calls": native.sim.get_physics_step_count() - initial_calls,
                "physics_calls_before_episode": initial_calls,
                "render_generations_before_episode": initial_renders,
                "render_generations_observed": native.sim.render_generation - initial_renders,
                "render_capture_calls": captures,
                "terminal_frame_omitted_due_to_native_autoreset": terminal_frame_omitted}
        if capture:
            media.end_episode()
        episodes.append(item)
        emit("episode", **item)
    details = {"suite": "native-isaaclab-cartpole", "source": identity,
               "task_id": spec["task"], "backend_preset": preset, "physics_manager": actual_manager,
               "physics_config_class": type(native.cfg.sim.physics).__name__, "simulation_device": str(native.device),
               "num_envs": 1, "physics_dt": native.physics_dt, "control_dt": native.step_dt,
               "decimation": native.cfg.decimation, "native_episode_horizon_steps": native.max_episode_length,
               "native_reward": True, "native_same_step_autoreset": True,
               "observation_order": ["cart_position", "pole_angle", "cart_velocity", "pole_angular_velocity"],
               "capture_renderer": "IsaacRtxRenderer" if capture else None,
               "capture_camera_is_auxiliary": True,
               "capture_advances_physics": False, "training_performed": False,
               "success_semantics": "Native survival to 5-second horizon; null when platform step limit ends earlier"}
    return episodes, trajectory, versions, details
