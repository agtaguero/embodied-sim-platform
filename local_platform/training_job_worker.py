"""Supervise separate native environment and external trainer processes."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
import uuid

from .model_control import atomic_json, bounded_json


def inherited_execution_fds():
    """Validate the controller's private JSON array of inherited lock FDs.

    Only descriptors explicitly passed by ModelControl may reach both native
    children. Missing metadata preserves standalone legacy worker behavior;
    malformed or closed descriptors fail before either child starts.
    """
    raw = os.environ.get("SIM_PLATFORM_EXECUTION_PASS_FDS")
    if raw is None:
        return ()
    try:
        values = json.loads(raw)
        if (not isinstance(values, list) or any(type(fd) is not int or fd < 3 for fd in values)
                or len(set(values)) != len(values)):
            raise ValueError("expected distinct non-standard file descriptors")
        for fd in values:
            os.fstat(fd)
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise ValueError("Invalid inherited execution capacity descriptors") from exc
    return tuple(values)


def main():
    parent = os.getppid()
    if sys.platform == "linux":
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
            raise RuntimeError("Unable to bind training job to its parent process")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    config = bounded_json(args.config)
    pass_fds = inherited_execution_fds()
    folder = args.output_dir
    shard = {"project_id": "local-default", "session_id": config["id"], "shard_id": "shard-0", "worker_epoch": uuid.uuid4().hex}
    token = secrets.token_urlsafe(32)
    environment = {**shard, "token": token, "num_envs": 1, "horizon": 200,
                   "max_env_steps": config["max_env_steps"], "max_commands": config["max_env_steps"] + 10000,
                   "max_wall_seconds": config["max_wall_seconds"], "port": 0}
    atomic_json(folder / "environment-private.json", environment)
    with (folder / "environment.log").open("w") as log:
        env = subprocess.Popen([sys.executable, "-u", "-m", "local_platform.training_env", "--config",
            str(folder / "environment-private.json"), "--ready-file", str(folder / "ready-private.json")],
            stdout=log, stderr=subprocess.STDOUT, pass_fds=pass_fds)
        trainer = None
        try:
            started = time.monotonic()
            ready_path = folder / "ready-private.json"
            while not ready_path.exists():
                if env.poll() is not None:
                    raise RuntimeError("训练环境启动失败：" + (folder / "environment.log").read_text()[-2000:])
                if time.monotonic() - started > 30:
                    raise RuntimeError("训练环境启动超时")
                time.sleep(.05)
            ready = bounded_json(ready_path)
            training = {key: config[key] for key in ("iterations", "population", "episodes_per_candidate", "seed", "max_wall_seconds", "max_env_steps")}
            training.update(endpoint=ready["endpoint"], token=token, shard=shard)
            atomic_json(folder / "trainer-private.json", training)
            trainer = subprocess.Popen([sys.executable, "-u", "-m", "local_platform.trainer", "--config",
                str(folder / "trainer-private.json"), "--output-dir", str(folder)], pass_fds=pass_fds)
            while trainer.poll() is None:
                if env.poll() is not None:
                    raise RuntimeError("训练过程中环境进程中断")
                if time.monotonic() - started > config["max_wall_seconds"]:
                    raise RuntimeError("训练超过墙钟预算")
                time.sleep(.1)
            return trainer.returncode
        finally:
            for process in (trainer, env):
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
