"""One process per real local run. JSONL progress; immutable terminal result."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def emit(kind: str, **values):
    print(json.dumps({"type": kind, **values}, ensure_ascii=False, allow_nan=False), flush=True)


def version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def settings(spec):
    normalized = dict(spec)
    for field in ("benchmark", "task", "backend", "policy"):
        normalized[field] = spec.get(field + "_id", spec.get(field))
    normalized["policy"] = normalized["policy"] or "random"
    for field, default, low, high in (("episodes", 3, 1, 100), ("max_steps", 200, 1, 10000), ("seed", 0, 0, 2**31 - 1)):
        value = spec.get(field, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{field} must be an integer in [{low}, {high}]")
        normalized[field] = value
    return normalized


def record(trajectory, episode, step, observation):
    import numpy as np
    if episode != 0 or len(trajectory) >= 1001:
        return
    values = np.asarray(observation, dtype=float).reshape(-1)[:8]
    if not np.all(np.isfinite(values)):
        raise RuntimeError("Non-finite observation from simulator")
    trajectory.append({"step": step, "values": values.tolist()})


def run_gym(spec):
    import gymnasium as gym
    import numpy as np
    from local_platform.runtimes import TASKS
    if spec["task"] not in {key for key, _ in TASKS[spec["benchmark"]]}:
        raise ValueError("Unregistered Gymnasium environment")
    env = gym.make(spec["task"])
    episodes, trajectory = [], []
    try:
        for episode in range(spec["episodes"]):
            obs, info = env.reset(seed=spec["seed"] + episode)
            env.action_space.seed(spec["seed"] + episode)
            record(trajectory, episode, 0, obs)
            reward_sum = 0.0
            terminated = truncated = False
            success = None
            for step in range(1, spec["max_steps"] + 1):
                if spec["policy"] == "random":
                    action = env.action_space.sample()
                elif spec["policy"] == "zero":
                    action = 0 if isinstance(env.action_space, gym.spaces.Discrete) else np.zeros(env.action_space.shape, dtype=env.action_space.dtype)
                elif spec["policy"] == "controller" and spec["task"] == "CartPole-v1":
                    action = int(float(obs[2]) + 0.16 * float(obs[3]) + 0.02 * float(obs[0]) + 0.04 * float(obs[1]) > 0)
                elif spec["policy"] == "controller" and spec["task"] == "Pendulum-v1":
                    angle = np.arctan2(obs[1], obs[0])
                    action = np.array([np.clip(-4.0 * angle - 1.2 * obs[2], -2, 2)], dtype=np.float32)
                elif spec["policy"] == "controller" and spec["task"] == "MountainCarContinuous-v0":
                    action = np.array([1.0 if obs[1] >= 0 else -1.0], dtype=np.float32)
                else:
                    raise ValueError("Unsupported policy / task combination")
                obs, reward, terminated, truncated, info = env.step(action)
                reward_sum += float(reward)
                if not math.isfinite(reward_sum):
                    raise RuntimeError("Non-finite reward from simulator")
                record(trajectory, episode, step, obs)
                if "success" in info:
                    success = bool(info["success"])
                elif "is_success" in info:
                    success = bool(info["is_success"])
                if step == spec["max_steps"] and not terminated:
                    truncated = True
                if step % max(1, spec["max_steps"] // 20) == 0 or terminated or truncated:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], reward=reward_sum, progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if terminated or truncated:
                    break
            item = {"episode": episode + 1, "seed": spec["seed"] + episode, "reward": reward_sum, "steps": step, "success": success, "terminated": bool(terminated), "truncated": bool(truncated)}
            episodes.append(item)
            emit("episode", **item)
    finally:
        env.close()
    return episodes, trajectory, {"gymnasium": version("gymnasium"), "mujoco": version("mujoco")}, {"success_definition": "Native success flag when supplied; otherwise unknown. Reward is not a benchmark score."}


def run_robosuite(spec):
    import numpy as np
    import robosuite
    from robosuite.controllers import load_composite_controller_config
    from local_platform.runtimes import TASKS
    if spec["task"] not in {key for key, _ in TASKS["robosuite"]} or spec["policy"] not in ("random", "zero"):
        raise ValueError("Unregistered robosuite task or policy")
    controller = load_composite_controller_config(controller="BASIC", robot="Panda")
    episodes, trajectory = [], []
    env = None
    try:
        for episode in range(spec["episodes"]):
            if env is not None:
                env.close()
            env = robosuite.make(spec["task"], robots="Panda", controller_configs=controller, has_renderer=False,
                                 has_offscreen_renderer=False, use_camera_obs=False, control_freq=20,
                                 horizon=spec["max_steps"], ignore_done=False, reward_shaping=False,
                                 seed=spec["seed"] + episode)
            np.random.seed(spec["seed"] + episode)
            rng = np.random.default_rng(spec["seed"] + episode)
            obs = env.reset()
            record(trajectory, episode, 0, obs["robot0_proprio-state"])
            lower, upper = env.action_spec
            total = 0.0
            success = False
            done = False
            for step in range(1, spec["max_steps"] + 1):
                action = rng.uniform(lower, upper) if spec["policy"] == "random" else np.zeros_like(lower)
                obs, reward, done, info = env.step(action)
                total += float(reward)
                success = success or bool(env._check_success())
                record(trajectory, episode, step, obs["robot0_proprio-state"])
                if step % max(1, spec["max_steps"] // 20) == 0 or done:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], reward=total, progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if done:
                    break
            item = {"episode": episode + 1, "seed": spec["seed"] + episode, "reward": total, "steps": step, "success": success, "terminated": False, "truncated": step >= spec["max_steps"]}
            episodes.append(item)
            emit("episode", **item)
    finally:
        if env is not None:
            env.close()
    return episodes, trajectory, {"robosuite": version("robosuite"), "mujoco": version("mujoco")}, {"robot": "Panda", "controller": "BASIC", "success_definition": "Native task _check_success observed at any step; random/zero-action smoke test only."}


def run_mujoco_physics(spec):
    import mujoco
    import numpy as np
    if spec["task"] != "cube-drop" or spec["policy"] != "passive":
        raise ValueError("Physics Lab only supports passive cube-drop")
    xml = '''<mujoco model="cube-drop-v1"><option timestep="0.016666666666666666" gravity="0 0 -9.81"/><worldbody><geom type="plane" size="5 5 .1"/><body name="cube" pos="0 0 2"><freejoint/><geom type="box" size=".25 .25 .25" mass="1"/></body></worldbody></mujoco>'''
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    episodes, trajectory = [], []
    for episode in range(spec["episodes"]):
        mujoco.mj_resetData(model, data)
        mujoco.mj_forward(model, data)
        record(trajectory, episode, 0, data.qpos[:3])
        for step in range(1, spec["max_steps"] + 1):
            mujoco.mj_step(model, data)
            if not np.all(np.isfinite(data.qpos)):
                raise RuntimeError("Non-finite MuJoCo physics state")
            record(trajectory, episode, step, data.qpos[:3])
            if step % max(1, spec["max_steps"] // 20) == 0:
                emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], progress=(episode + step / spec["max_steps"]) / spec["episodes"])
        z = float(data.qpos[2])
        item = {"episode": episode + 1, "reward": 0.0, "steps": spec["max_steps"], "success": bool(abs(z - .25) < .04 and abs(float(data.qvel[2])) < .1), "terminated": False, "truncated": True, "final_height_m": z}
        episodes.append(item)
        emit("episode", **item)
    return episodes, trajectory, {"mujoco": version("mujoco")}, {"success_definition": "Physics check: final cube center within 0.04 m of 0.25 m, vertical speed below 0.1 m/s.", "time_step_seconds": 1 / 60, "initial_height_m": 2.0, "cube_size_m": .5, "mass_kg": 1.0, "solver_settings": "MuJoCo defaults; results are not asserted numerically equal to Isaac backends."}


def run_maniskill(spec):
    """Native ManiSkill task, one CPU PhysX world, with rendering disabled.

    https://maniskill.readthedocs.io/en/latest/user_guide/getting_started/installation.html
    https://maniskill.readthedocs.io/en/latest/api/mani_skill/
    """
    os.environ.setdefault("MS_ASSET_DIR", str(ROOT / ".cache/maniskill"))
    os.environ.setdefault("MS_SKIP_ASSET_DOWNLOAD_PROMPT", "1")
    import gymnasium as gym
    import mani_skill.envs  # registers the native tasks with Gymnasium
    import numpy as np
    import torch
    from local_platform.runtimes import TASKS
    if spec["task"] not in {key for key, _ in TASKS["maniskill"]} or spec["policy"] not in ("random", "zero"):
        raise ValueError("Unregistered ManiSkill task or policy")
    torch.set_num_threads(1)
    env = gym.make(spec["task"], num_envs=1, obs_mode="state", control_mode="pd_joint_delta_pos",
                   reward_mode="normalized_dense", sim_backend="physx_cpu", render_backend="none")
    episodes, trajectory = [], []

    def array(value):
        return value.detach().cpu().numpy() if isinstance(value, torch.Tensor) else np.asarray(value)

    try:
        for episode in range(spec["episodes"]):
            obs, info = env.reset(seed=spec["seed"] + episode)
            env.action_space.seed(spec["seed"] + episode)
            record(trajectory, episode, 0, array(obs))
            total = 0.0
            success = False
            terminated = truncated = False
            for step in range(1, spec["max_steps"] + 1):
                action = env.action_space.sample() if spec["policy"] == "random" else np.zeros(env.action_space.shape, dtype=env.action_space.dtype)
                obs, reward, native_terminated, native_truncated, info = env.step(action)
                total += float(array(reward).reshape(-1)[0])
                if not math.isfinite(total):
                    raise RuntimeError("Non-finite ManiSkill reward")
                terminated = bool(array(native_terminated).reshape(-1)[0])
                truncated = bool(array(native_truncated).reshape(-1)[0])
                success = success or bool(array(info["success"]).reshape(-1)[0])
                record(trajectory, episode, step, array(obs))
                if step == spec["max_steps"] and not terminated:
                    truncated = True
                if step % max(1, spec["max_steps"] // 20) == 0 or terminated or truncated:
                    emit("progress", episode=episode + 1, episodes=spec["episodes"], step=step, max_steps=spec["max_steps"], reward=total, progress=(episode + step / spec["max_steps"]) / spec["episodes"])
                if terminated or truncated:
                    break
            item = {"episode": episode + 1, "seed": spec["seed"] + episode, "reward": total, "steps": step,
                    "success": success, "terminated": terminated, "truncated": truncated}
            episodes.append(item)
            emit("episode", **item)
    finally:
        env.close()
    return episodes, trajectory, {"mani-skill": version("mani-skill"), "sapien": version("sapien"), "torch": version("torch"), "gymnasium": version("gymnasium")}, {
        "robot": "panda", "controller": "pd_joint_delta_pos", "sim_backend": "physx_cpu", "render_backend": "none", "observation_mode": "state",
        "success_definition": "Native ManiSkill info.success observed at any step; random/zero-action smoke test only.",
    }


def main():
    # A local service crash must not leave a native simulator holding the GPU.
    # prctl also covers SIGKILL of the API process, which ordinary finally cannot.
    if sys.platform == "linux":
        import ctypes
        import signal
        parent_pid = os.getppid()
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Could not install parent-death signal")
        if os.getppid() != parent_pid:
            raise SystemExit("Parent exited during worker startup")
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("NUMBA_CACHE_DIR", str(args.output_dir / "numba-cache"))
    os.environ.setdefault("MUJOCO_GL", "egl")
    started = time.time()
    shutdown_callbacks = []
    exit_code = 1
    try:
        spec = settings(json.loads(args.spec.read_text()))
        emit("log", level="info", message=f"Real local runtime: {spec['benchmark']} / {spec['task']} / {spec['backend']}. Environment smoke test, not model benchmark scoring.")
        if spec["benchmark"] in ("classic-control", "mujoco"):
            expected = "cpu" if spec["benchmark"] == "classic-control" else "mujoco"
            if spec["backend"] != expected:
                raise ValueError("Wrong backend for native Gymnasium task")
            episodes, trajectory, versions, details = run_gym(spec)
        elif spec["benchmark"] == "robosuite" and spec["backend"] == "mujoco":
            episodes, trajectory, versions, details = run_robosuite(spec)
        elif spec["benchmark"] == "maniskill" and spec["backend"] == "sapien":
            episodes, trajectory, versions, details = run_maniskill(spec)
        elif spec["benchmark"] == "physics-lab" and spec["backend"] == "mujoco":
            episodes, trajectory, versions, details = run_mujoco_physics(spec)
        elif spec["benchmark"] == "physics-lab" and spec["backend"] in ("physx", "newton"):
            from local_platform.runners.isaac62 import run
            episodes, trajectory, versions, details = run(spec, emit, record, shutdown_callbacks.append)
        else:
            raise ValueError("This runtime is not implemented or not validated; no mock fallback is available")
        known = [item["success"] for item in episodes if item["success"] is not None]
        result = {
            "validation_kind": "environment_smoke_test", "episodes": episodes, "trajectory": trajectory,
            "summary": {"episodes": len(episodes), "completed_episodes": len(episodes), "mean_reward": sum(item["reward"] for item in episodes) / len(episodes),
                        "mean_steps": sum(item["steps"] for item in episodes) / len(episodes), "total_steps": sum(item["steps"] for item in episodes),
                        "success_rate": sum(known) / len(known) if known else None, "duration_seconds": time.time() - started},
            "provenance": {"benchmark": spec["benchmark"], "task": spec["task"], "backend": spec["backend"], "policy": spec["policy"], "seed": spec["seed"], "versions": versions,
                           "python": sys.version.split()[0], "executable": sys.executable, "is_mock": False, "eligible_for_comparison": False, **details},
        }
        temp = args.output_dir / "result.json.tmp"
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        temp.replace(args.output_dir / "result.json")
        emit("result", result_path=str(args.output_dir / "result.json"), summary=result["summary"], validation_kind="environment_smoke_test")
        exit_code = 0
        return 0
    except Exception as exc:
        emit("log", level="error", message=f"{type(exc).__name__}: {exc}")
        traceback.print_exc(file=sys.stderr)
        return 1
    finally:
        # Isaac Kit fast shutdown may terminate the process here. The result is
        # already atomic and flushed; failures retain a nonzero process status.
        for shutdown in reversed(shutdown_callbacks):
            shutdown(exit_code=exit_code)


if __name__ == "__main__":
    raise SystemExit(main())
