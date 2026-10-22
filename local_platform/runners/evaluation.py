"""Native environment runner for the fixed, learned continuous-control baseline."""
import os
import sys


def run(spec, emit, record, policy_config, media):
    import gymnasium as gym
    import numpy as np
    import importlib.metadata
    from local_platform.policy_client import PolicyClient, PolicyError
    expected = {"benchmark": "mujoco", "task": "InvertedPendulum-v5", "backend": "mujoco",
                "policy": "registered_model", "episodes": 10, "max_steps": 200, "seed": 100000}
    if any(spec.get(key) != value for key, value in expected.items()):
        raise ValueError("Model evaluation requires the fixed inverted-pendulum-baseline.v1 protocol")
    if policy_config["binding"]["model_id"] != spec["model_id"]:
        raise ValueError("Policy model identity differs from requested evaluation")
    client = PolicyClient(policy_config["endpoint"], policy_config["scope"], policy_config["binding"], policy_config["token"])
    client.describe()
    env = gym.make(spec["task"], **({"render_mode": "rgb_array"} if media.enabled else {}))
    episodes, trajectory = [], []
    prediction_ns = 0
    try:
        for episode in range(spec["episodes"]):
            seed = spec["seed"] + episode
            obs, _ = env.reset(seed=seed)
            episode_id = f"case-{seed}"
            context_id = client.open_episode("env-0", episode_id, policy_seed=seed)
            total, steps, outcome = 0., 0, "TASK_FAILURE"
            terminated = truncated = False
            error = None
            record(trajectory, episode, 0, obs)
            if media.enabled:
                media.start_episode(episode + 1)
                media.capture(env.render(), step=0, simulation_time=0.)
            try:
                for step in range(spec["max_steps"]):
                    try:
                        prediction = client.act(context_id, "env-0", episode_id, step + 1,
                                                np.asarray(obs, dtype="<f4"))
                    except PolicyError as exc:
                        if exc.code != "POLICY_ERROR" or exc.accepted is not True:
                            raise
                        outcome, error = "POLICY_ERROR", str(exc)
                        break
                    prediction_ns += prediction.prediction_compute_ns
                    obs, reward, terminated, truncated, _ = env.step(prediction.action)
                    steps += 1
                    total += float(reward)
                    if not np.isfinite(total):
                        raise RuntimeError("Non-finite evaluation reward")
                    record(trajectory, episode, steps, obs)
                    sim_time = steps * env.unwrapped.dt
                    if media.should_capture(sim_time):
                        media.capture(env.render(), step=steps, simulation_time=sim_time)
                    if steps == spec["max_steps"]:
                        truncated = not terminated
                    if steps % 20 == 0:
                        emit("progress", episode=episode + 1, episodes=spec["episodes"], step=steps,
                             max_steps=spec["max_steps"], reward=total, progress=(episode + steps / spec["max_steps"]) / spec["episodes"])
                    if terminated or truncated:
                        break
            finally:
                client.close_episode(context_id, "env-0", episode_id)
            success = outcome != "POLICY_ERROR" and steps == spec["max_steps"] and not terminated
            if success:
                outcome = "SUCCESS"
            item = {"episode": episode + 1, "case_id": episode_id, "seed": seed, "reward": total, "steps": steps,
                    "success": success, "terminated": bool(terminated), "truncated": bool(truncated),
                    "outcome": outcome, "policy_error": error}
            episodes.append(item)
            if media.enabled:
                media.end_episode()
            emit("episode", **item)
    finally:
        env.close()
        client.close()
    if "local_platform.policy_adapter" in sys.modules or "safetensors" in sys.modules:
        raise RuntimeError("Environment process unexpectedly imported model loading code")
    fixed = policy_config["model_identity"]
    return episodes, trajectory, {"gymnasium": importlib.metadata.version("gymnasium"), "mujoco": importlib.metadata.version("mujoco")}, {
        "model_id": spec["model_id"], "model_manifest_sha256": fixed["model_manifest_sha256"],
        "weights_sha256": fixed["weights_sha256"], "protocol_sha256": fixed["protocol_sha256"],
        "evaluation_protocol": fixed["protocol"], "policy_epoch": policy_config["scope"]["policy_epoch"],
        "policy_binding": policy_config["binding"], "inference_mode": "REMOTE_GRPC",
        "policy_process_separation": True, "environment_pid": os.getpid(),
        "prediction_compute_ns_total": prediction_ns, "policy_error_cases": sum(e["outcome"] == "POLICY_ERROR" for e in episodes),
        "success_definition": fixed["protocol"]["success_definition"], "case_coverage": len(episodes) / spec["episodes"],
    }
