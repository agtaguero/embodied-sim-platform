"""Independent NumPy CEM trainer; all environment execution happens over gRPC."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time

import numpy as np
from safetensors.numpy import save_file

from local_platform.policy_adapter import linear_tanh_action
from local_platform.training_client import TrainingClient
from local_platform.rpc import simulation_pb2 as pb


def emit(kind, **data):
    print(json.dumps({"type": kind, **data}, allow_nan=False), flush=True)


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False))
    temporary.replace(path)


def train(config, output_dir):
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    population = int(config.get("population", 16))
    iterations = int(config.get("iterations", 10))
    repeats = int(config.get("episodes_per_candidate", 2))
    seed = int(config.get("seed", 42))
    wall_budget = float(config.get("max_wall_seconds", 300))
    step_budget = int(config.get("max_env_steps", 250000))
    if not 4 <= population <= 64 or not 1 <= iterations <= 30 or not 1 <= repeats <= 5:
        raise ValueError("CEM requires population 4–64, iterations 1–30, episodes_per_candidate 1–5")
    if seed < 0 or seed + (iterations + 3) * repeats >= 100000 or not 1 <= wall_budget <= 3600 or not 1 <= step_budget <= 1000000:
        raise ValueError("Invalid training-only seed range or resource budget")
    elite_count = max(2, int(population * .25))
    rng = np.random.default_rng(seed)
    mean, std = np.zeros(5, dtype=np.float64), np.full(5, float(config.get("initial_std", 2.)))
    if not np.isfinite(std).all() or not .01 <= std[0] <= 20:
        raise ValueError("initial_std must lie in [.01,20]")
    best, best_score = mean.copy(), float("-inf")
    started = time.monotonic()
    transitions = 0
    episodes_count = 0
    observed_goldens = []
    history = []
    used_seeds = set()
    updates = 0

    with TrainingClient(config["endpoint"], config["token"], config["shard"], timeout=min(10., wall_budget)) as client:
        if client.n != 1:
            raise ValueError("The initial CEM trainer requires one native environment slot")

        def evaluate(parameters, seeds, tag):
            nonlocal transitions, episodes_count
            W = np.asarray(parameters[:4].reshape(1, 4), dtype=np.float32)
            b = np.asarray(parameters[4:], dtype=np.float32)
            returns = []
            for episode_seed in seeds:
                if time.monotonic() - started >= wall_budget:
                    raise TimeoutError("Training wall-clock budget exhausted")
                client.reset([episode_seed])
                used_seeds.add(int(episode_seed))
                reward = 0.
                while client.states[0] == pb.SLOT_STATE_ACTIVE:
                    if transitions >= step_budget or time.monotonic() - started >= wall_budget:
                        raise TimeoutError("Training transition or wall-clock budget exhausted")
                    observation = client.observations[0].copy()
                    action = linear_tanh_action(W, b, observation)
                    if len(observed_goldens) < 3:
                        observed_goldens.append(observation.tolist())
                    result = client.step(action.reshape(1, 1), tag)
                    if list(result.valid_transition) != [True]:
                        raise RuntimeError("Training received an invalid transition")
                    transitions += 1
                    reward += result.rewards[0]
                returns.append(reward)
                episodes_count += 1
            return float(np.mean(returns)), returns

        baseline_seeds = list(range(seed, seed + repeats))
        baseline, baseline_returns = evaluate(mean, baseline_seeds, "cem-baseline-zero")
        emit("training_started", baseline_mean_reward=baseline, baseline_returns=baseline_returns,
             population=population, iterations=iterations, trainer_pid=os.getpid())
        for iteration in range(iterations):
            candidates = rng.normal(mean, std, size=(population, 5))
            candidates[0] = mean
            if iteration:
                candidates[1] = best
            episode_seeds = [seed + (iteration + 1) * repeats + offset for offset in range(repeats)]
            scores, episode_returns = [], []
            for index, parameters in enumerate(candidates):
                score, returns = evaluate(parameters, episode_seeds, f"cem-{iteration:02d}-{index:02d}")
                scores.append(score)
                episode_returns.append(returns)
            elite_indices = np.argsort(scores)[-elite_count:]
            elite = candidates[elite_indices]
            previous = mean.copy()
            mean = .2 * mean + .8 * elite.mean(axis=0)
            std = np.maximum(.08, .2 * std + .8 * elite.std(axis=0))
            changed = bool(np.any(mean != previous))
            updates += int(changed)
            winner = int(np.argmax(scores))
            if scores[winner] > best_score:
                best_score, best = scores[winner], candidates[winner].copy()
            record = {"iteration": iteration + 1, "seeds": episode_seeds, "candidate_mean_rewards": scores,
                      "candidate_episode_returns": episode_returns, "elite_indices": elite_indices.tolist(),
                      "best_mean_reward": best_score, "population_mean_reward": float(np.mean(scores)),
                      "mean_parameters_before": previous.tolist(), "mean_parameters_after": mean.tolist(),
                      "standard_deviation": std.tolist(), "parameters_changed": changed,
                      "actual_transitions": transitions}
            history.append(record)
            emit("progress", iteration=iteration + 1, iterations=iterations, best_mean_reward=best_score,
                 population_mean_reward=record["population_mean_reward"], actual_transitions=transitions,
                 parameters_changed=changed, progress=(iteration + 1) / iterations)
            atomic_json(output / "training-progress.json", {"status": "running", "epochs": history,
                        "actual_transitions": transitions, "parameter_updates": updates})
        final, final_returns = evaluate(best, baseline_seeds, "cem-trained-check")
        W = np.asarray(best[:4].reshape(1, 4), dtype=np.float32)
        b = np.asarray(best[4:], dtype=np.float32)
        weights = output / "weights.safetensors"
        temporary = output / "weights.safetensors.tmp"
        save_file({"W": W, "b": b}, str(temporary))
        temporary.replace(weights)
        golden = [{"observation": observation, "action": linear_tanh_action(W, b, np.asarray(observation, dtype=np.float32)).tolist()}
                  for observation in observed_goldens]
        atomic_json(output / "golden.json", golden)
        report = {"status": "complete", "algorithm": "linear-tanh-v1", "optimizer": "cross-entropy-method",
            "model_kind": "continuous_control_baseline", "task_id": "InvertedPendulum-v5",
            "io_profile_id": "inverted-pendulum-state-v1", "trainer_pid": os.getpid(),
            "environment_endpoint": config["endpoint"], "shard": config["shard"],
            "population": population, "iterations": iterations, "episodes_per_candidate": repeats,
            "training_seeds": sorted(used_seeds), "evaluation_seed_minimum": 100000,
            "baseline_mean_reward": baseline, "baseline_returns": baseline_returns,
            "trained_check_mean_reward": final, "trained_check_returns": final_returns,
            "training_check_seeds": baseline_seeds, "improved_on_training_check": final > baseline,
            "actual_transitions": transitions, "episodes": episodes_count,
            "parameter_updates": updates, "parameters_changed": bool(updates and np.any(best != 0)),
            "epochs": history, "weights_sha256": hashlib.sha256(weights.read_bytes()).hexdigest(),
            "weights": "weights.safetensors", "golden": "golden.json",
            "duration_seconds": time.monotonic() - started,
            "environment_modules_loaded_in_trainer": any(name in sys.modules for name in ("gymnasium", "mujoco")),
            "score_scope": "Training diagnostics only; held-out evaluation is a separate process and seed range."}
        if report["environment_modules_loaded_in_trainer"] or not report["parameters_changed"]:
            raise RuntimeError("Training process isolation or parameter-update invariant failed")
        atomic_json(output / "training.json", report)
        atomic_json(output / "training-progress.json", {"status": "complete", "epochs": history,
                    "actual_transitions": transitions, "parameter_updates": updates})
        emit("result", output_dir=str(output), actual_transitions=transitions,
             baseline_mean_reward=baseline, trained_check_mean_reward=final, parameters_changed=True)
        return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if sys.platform == "linux":
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise RuntimeError("Cannot install parent-death signal")
        if os.getppid() != parent:
            return 1
    try:
        train(json.loads(args.config.read_text()), args.output_dir)
    except Exception as exc:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        atomic_json(args.output_dir / "training-error.json", {"status": "error", "error": f"{type(exc).__name__}: {exc}"})
        emit("error", error=f"{type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
