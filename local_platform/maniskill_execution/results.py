"""Read original PPO metrics and cross-check their native trajectory evidence."""
import hashlib
import json
import math
from pathlib import Path
import re

import h5py
import numpy as np


def _artifact(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing regular native evidence: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {"path": str(path), "sha256": digest.hexdigest(), "size_bytes": path.stat().st_size}


def collect(spec, log_path, *, exit_code):
    """Return complete native evidence, or raise without inventing task failures.

    PPO evaluates with ignore_terminations=True: a transient native success does
    not finish the episode. success_once and success_at_end remain separate.
    The log's native statistics are authoritative; HDF5 is a consistency check.
    """
    if exit_code != 0:
        raise ValueError(f"Native evaluator execution failed (exit {exit_code})")
    log_path = Path(log_path)
    with log_path.open("rb") as stream:
        log = stream.read(8 * 1024 * 1024 + 1)
    if len(log) > 8 * 1024 * 1024:
        raise ValueError("Native log exceeds the bounded collector budget")
    log = log.decode("utf-8", errors="replace")
    if "Traceback (most recent call last):" in log:
        raise ValueError("Native evaluator reported an execution traceback")
    counts = re.findall(r"^Evaluated (\d+) steps resulting in (\d+) episodes$", log, re.MULTILINE)
    expected = (str(spec["num_eval_steps"]), str(spec["requested_cases"]))
    if counts != [expected]:
        raise ValueError("Native evaluation did not complete the requested rollout")
    metrics = {}
    for name, raw in re.findall(r"^eval_(\w+)_mean=([^\s]+)$", log, re.MULTILINE):
        value = float(raw)
        if name in metrics or not math.isfinite(value):
            raise ValueError("Duplicate or nonfinite native metric")
        metrics[name] = value
    required = {"success_once", "success_at_end", "return", "episode_len", "reward"}
    if not required <= metrics.keys():
        raise ValueError("Native evaluator omitted its episode metrics")

    output = Path(spec["result_directory"])
    json_path, h5_path = output / "trajectory.json", output / "trajectory.h5"
    artifacts = {"metadata": _artifact(json_path), "trajectory": _artifact(h5_path), "log": _artifact(log_path)}
    metadata = json.loads(json_path.read_text())
    binding = spec["binding"]
    env = metadata["env_info"]
    kwargs = env["env_kwargs"]
    if (env["env_id"] != binding["task_id"] or env["max_episode_steps"] != binding["max_episode_steps"]
            or any(kwargs.get(k) != v for k, v in {"control_mode": binding["control_mode"],
                   "num_envs": 1, "obs_mode": "state", "sim_backend": "physx_cuda",
                   "reconfiguration_freq": 1}.items())):
        raise ValueError("Recorded native environment differs from the requested binding")
    episodes = metadata["episodes"]
    if len(episodes) != spec["requested_cases"]:
        raise ValueError("Native trajectory count differs from completed metrics")
    # MultiAgent records each native agent's controller, while env_kwargs retains
    # the common CLI mode. Keep exact robot order and keys from the fixed binding.
    robots = binding["robot_ids"]
    episode_control_mode = (binding["control_mode"] if len(robots) == 1 else
                            {f"{robot}-{i}": binding["control_mode"] for i, robot in enumerate(robots)})
    cases = []
    with h5py.File(h5_path, "r") as h5:
        expected_keys = {f"traj_{i}" for i in range(len(episodes))}
        if set(h5) != expected_keys:
            raise ValueError("Unexpected or missing native trajectory groups")
        for i, episode in enumerate(episodes):
            steps = binding["max_episode_steps"]
            if (episode["episode_id"] != i or episode["elapsed_steps"] != steps
                    or episode["control_mode"] != episode_control_mode):
                raise ValueError("Native episode identity or horizon differs")
            group = h5[f"traj_{i}"]
            actions, obs = group["actions"][:], group["obs"][:]
            success, truncated, rewards = group["success"][:], group["truncated"][:], group["rewards"][:]
            if (actions.shape != (steps, binding["action_dimension"])
                    or obs.shape != (steps + 1, binding["observation_dimension"]) or rewards.shape != (steps,)
                    or success.shape != (steps,) or success.dtype != np.bool_
                    or truncated.shape != (steps,) or truncated.dtype != np.bool_
                    or not truncated[-1] or truncated[:-1].any()
                    or not all(np.isfinite(a).all() for a in (actions, obs, rewards))):
                raise ValueError("Invalid or partial native trajectory arrays")
            if spec.get("paired") and i == 0:
                first = json.loads((Path(spec["cwd"]) / "first-action.json").read_bytes())
                if (first["checkpoint_sha256"] != binding["checkpoint"]["sha256"] or first["applied_step"] != 1
                        or not np.array_equal(first["action"], actions[0])
                        or first["state_sha256"] != hashlib.sha256(obs[0].tobytes()).hexdigest()):
                    raise ValueError("Paired first state or action differs from the native trajectory")
            once, end = bool(success.any()), bool(success[-1])
            if episode["success"] is not end:
                raise ValueError("Native metadata and trajectory final success differ")
            cases.append({"episode_index": i, "native_episode_seed": episode["episode_seed"],
                          "steps": steps, "success_once": once, "success_at_end": end,
                          "return": float(rewards.sum(dtype=np.float64)),
                          "trajectory_key": f"traj_{i}", "video": _artifact(output / f"{i}.mp4")})
    checks = {"success_once": np.mean([c["success_once"] for c in cases]),
              "success_at_end": np.mean([c["success_at_end"] for c in cases]),
              "episode_len": np.mean([c["steps"] for c in cases]),
              "return": np.mean([c["return"] for c in cases]),
              "reward": np.mean([c["return"] / c["steps"] for c in cases])}
    for name, value in checks.items():
        if not math.isclose(metrics[name], value, rel_tol=1e-5, abs_tol=1e-6):
            raise ValueError(f"Native {name} metric disagrees with recorded trajectory")
    return {"status": "completed", "metrics": metrics, "cases": cases, "artifacts": artifacts,
            "requested_cases": spec["requested_cases"], "completed_cases": len(cases),
            "execution_errors": 0, "official_score_comparable": False,
            "video_decode_verified": False, "catalog_sha256": spec["catalog_sha256"]}
