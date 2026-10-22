"""Native LIBERO cases driven exclusively by the isolated policy gRPC service."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import random
import sys

from local_platform.runners import libero as native
from local_platform.vla import profile


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_protocol(spec, policy_config):
    fixed = policy_config["model_identity"]
    protocol = fixed["protocol"]
    for key in ("episodes", "max_steps", "seed", "init_state_index"):
        if type(spec.get(key)) is not int:
            raise ValueError(f"LIBERO evaluation requires an integer {key}")
    expected = profile.protocol(spec["task"], spec["init_state_index"], spec["episodes"])
    if _canonical(protocol) != _canonical(expected):
        raise ValueError("Frozen policy protocol differs from the registered LIBERO case protocol")
    if fixed["protocol_sha256"] != hashlib.sha256(_canonical(protocol).encode()).hexdigest():
        raise ValueError("Frozen LIBERO protocol hash differs from its contents")
    for key in ("benchmark", "task", "backend"):
        if spec.get(key) != protocol[key + "_id"]:
            raise ValueError(f"LIBERO evaluation {key} differs from the frozen protocol")
    for key in ("episodes", "max_steps", "seed", "init_state_index"):
        if spec[key] != protocol[key]:
            raise ValueError(f"LIBERO evaluation {key} differs from the frozen protocol")
    if spec.get("policy") != "registered_model" or policy_config["binding"]["model_id"] != spec.get("model_id"):
        raise ValueError("LIBERO evaluation requires its frozen registered model")
    return protocol


def _raw_observation(observation):
    import numpy as np

    result = {}
    for name, (dtype, shape) in profile.OBSERVATIONS.items():
        value = np.asarray(observation[name])
        if value.shape != shape or not np.isfinite(value).all():
            raise RuntimeError(f"Native LIBERO observation {name} has invalid shape or values")
        if dtype == "uint8" and value.dtype != np.uint8:
            raise RuntimeError(f"Native LIBERO image {name} is not uint8 RGB")
        # Native MuJoCo state is float64; the shared transport fixes float32.
        # Images retain the unmodified OpenGL row/column convention for adapters.
        result[name] = np.array(value, dtype=dtype, order="C", copy=True)
    return result


def run(spec, emit, record, policy_config, media=None, *, output_dir, source_path=None):
    import numpy as np
    from local_platform.policy_client import PolicyClient, PolicyError

    protocol = _validate_protocol(spec, policy_config)
    identity = native.source_identity(source_path)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    config_file = native._configure_source(output_dir, identity["source_path"])
    import torch
    import libero.libero as native_libero
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import OffScreenRenderEnv

    if Path(native_libero.__file__).resolve().parent != Path(identity["source_path"]) / "libero/libero":
        raise RuntimeError("Imported LIBERO package differs from the frozen source")
    if Path(native_libero.config_file).resolve() != config_file:
        raise RuntimeError("LIBERO was imported before its isolated run configuration")
    suite = benchmark.get_benchmark_dict()["libero_10"](task_order_index=0)
    if tuple(suite.get_task_names()) != native.TASK_IDS:
        raise RuntimeError("Native LIBERO task order differs from the frozen catalog")
    task_index = native.TASK_IDS.index(spec["task"])
    task = suite.get_task(task_index)
    if task.name != spec["task"] or not task.language.strip():
        raise RuntimeError("Native task identity or language instruction is invalid")
    bddl_file = Path(suite.get_task_bddl_file_path(task_index))
    init_file = Path(identity["source_path"]) / "libero/libero/init_files" / task.problem_folder / task.init_states_file
    # Upstream's loader uses pickle for reference states. source_identity above
    # verifies the complete pinned upstream init_files tree before that loader.
    initial_states = suite.get_task_init_states(task_index)
    if len(initial_states) != 50 or max(protocol["initial_state_indices"]) >= len(initial_states):
        raise RuntimeError("Native LIBERO reference state catalog differs from the 50 frozen cases")
    rendering = media is not None and media.enabled
    client = PolicyClient(policy_config["endpoint"], policy_config["scope"], policy_config["binding"], policy_config["token"])
    env = None
    episodes, trajectory = [], []
    prediction_ns = 0
    trace = None
    trace_rows = trace_bytes = 0
    trace_digest = hashlib.sha256()
    trace_path = output_dir / "policy-actions.jsonl"
    trace_partial = output_dir / ".policy-actions.partial"

    def capture(obs, step, simulation_time):
        if rendering and media.should_capture(simulation_time):
            # Video is upright using LIBERO VideoWriter's vertical flip. This is
            # deliberately independent of the raw images sent to the model.
            media.capture(np.ascontiguousarray(obs["agentview_image"][::-1]),
                          step=step, simulation_time=simulation_time)

    def state_values(obs):
        return np.concatenate([np.asarray(obs[key]) for key in
                               ("robot0_eef_pos", "robot0_eef_quat", "robot0_gripper_qpos")])

    try:
        if trace_path.exists():
            raise RuntimeError("An action trace already exists for this run")
        trace = trace_partial.open("x", encoding="utf-8")
        client.describe()
        env = OffScreenRenderEnv(bddl_file_name=str(bddl_file), robots=["Panda"], controller="OSC_POSE",
            initialization_noise=None, control_freq=protocol["control_frequency_hz"],
            horizon=protocol["max_steps"] + protocol["warmup_steps"] + 1,
            use_camera_obs=True, has_offscreen_renderer=True,
            camera_names=["agentview", "robot0_eye_in_hand"], camera_heights=256, camera_widths=256)
        low, high = (np.asarray(value) for value in env.env.action_spec)
        if low.shape != (7,) or high.shape != (7,) or not np.all(low == -1.) or not np.all(high == 1.):
            raise RuntimeError("Native LIBERO Panda OSC_POSE command bounds differ from [-1,1]^7")
        physics_dt = float(env.env.model_timestep)
        emit("log", level="info", message=f"Native LIBERO-10: {task.language}; remote policy; ten open-gripper warmup steps excluded from scoring")
        for episode, init_index in enumerate(protocol["initial_state_indices"]):
            seed = protocol["seed"] + episode
            case_id = f"case-{task.name}-init-{init_index}-seed-{seed}"
            initial_state = np.asarray(initial_states[init_index], dtype="<f8")
            if initial_state.ndim != 1 or not np.isfinite(initial_state).all():
                raise RuntimeError("Native LIBERO reference initial state is malformed")
            reference_hash = hashlib.sha256(initial_state.tobytes()).hexdigest()
            random.seed(seed)
            np.random.seed(seed)
            torch.manual_seed(seed)
            env.seed(seed)
            env.reset()
            obs = env.set_init_state(initial_state.copy())
            before = float(env.sim.data.time)
            for _ in range(protocol["warmup_steps"]):
                obs, _, _, _ = env.step(np.asarray(protocol["warmup_action"], dtype=np.float64))
            warmup_seconds = float(env.sim.data.time) - before
            if not math.isclose(warmup_seconds, protocol["warmup_steps"] / protocol["control_frequency_hz"], abs_tol=1e-6):
                raise RuntimeError("Native LIBERO warmup duration differs from the fixed control rate")
            episode_start = float(env.sim.data.time)
            warmup_state_hash = hashlib.sha256(np.asarray(env.get_sim_state(), dtype="<f8").tobytes()).hexdigest()
            success_after_warmup = bool(env.check_success())
            record(trajectory, episode, 0, state_values(obs))
            if rendering:
                media.start_episode(episode + 1)
                capture(obs, 0, 0.)
            context_id = client.open_episode("env-0", case_id, policy_seed=seed)
            reward_sum, steps, sim_time = 0., 0, 0.
            success = terminated = success_after_warmup
            truncated = False
            outcome, error = "TASK_FAILURE", None
            try:
                for sequence in range(1, protocol["max_steps"] + 1):
                    if success:
                        # The native BDDL condition may already hold at the
                        # scoring time origin. Never add a fabricated action or
                        # include warmup rewards to represent that success.
                        break
                    try:
                        prediction = client.act_observation(context_id, "env-0", case_id, sequence,
                            _raw_observation(obs), instruction=task.language, task_id=task.name,
                            rpc_timeout=10., recovery_timeout=300.)
                    except PolicyError as exc:
                        if exc.code != "POLICY_ERROR" or exc.accepted is not True:
                            raise
                        outcome, error = "POLICY_ERROR", str(exc)
                        break
                    action = np.asarray(prediction.action)
                    if action.shape != (7,) or action.dtype != np.float32 or not np.isfinite(action).all() or np.any(np.abs(action) > 1.):
                        raise RuntimeError("Policy returned an invalid LIBERO environment command")
                    prediction_ns += prediction.prediction_compute_ns
                    obs, reward, done, _ = env.step(action)
                    steps += 1
                    reward_sum += float(reward)
                    if not math.isfinite(reward_sum):
                        raise RuntimeError("Native LIBERO returned non-finite reward")
                    success = bool(env.check_success())
                    terminated = bool(done) or success
                    sim_time = float(env.sim.data.time) - episode_start
                    # Record only commands for which native env.step returned.
                    # Warmup, unexecuted chunk predictions and RPC retries are excluded.
                    entry = {"episode": episode + 1, "case_id": case_id, "step": steps,
                        "inference_seq": prediction.inference_seq,
                        "observation_payload_sha256": prediction.payload_sha256,
                        "action": action.tolist(), "chunk_id": prediction.chunk_id,
                        "chunk_offset": prediction.chunk_offset,
                        "prediction_horizon": prediction.prediction_horizon,
                        "execution_horizon": prediction.execution_horizon,
                        "prediction_compute_ns": prediction.prediction_compute_ns,
                        "simulation_time_seconds": sim_time, "reward": float(reward),
                        "native_success": success, "native_done": bool(done),
                        "state_after": state_values(obs).tolist()}
                    line = _canonical(entry) + "\n"
                    encoded = line.encode("utf-8")
                    trace_bytes += len(encoded)
                    if trace_bytes > 16 * 1024**2:
                        raise RuntimeError("Action trace exceeded its bounded artifact budget")
                    trace.write(line)
                    trace.flush()
                    trace_digest.update(encoded)
                    trace_rows += 1
                    record(trajectory, episode, steps, state_values(obs))
                    capture(obs, steps, sim_time)
                    if steps % 20 == 0 or terminated:
                        emit("progress", episode=episode + 1, episodes=protocol["episodes"], step=steps,
                            max_steps=protocol["max_steps"], reward=reward_sum,
                            progress=(episode + steps / protocol["max_steps"]) / protocol["episodes"])
                    if terminated:
                        break
                if outcome != "POLICY_ERROR":
                    outcome = "SUCCESS" if success else "TASK_FAILURE"
                    truncated = steps == protocol["max_steps"] and not terminated
            finally:
                client.close_episode(context_id, "env-0", case_id)
            if not math.isclose(sim_time, steps / protocol["control_frequency_hz"], abs_tol=1e-6):
                raise RuntimeError("Native LIBERO elapsed time differs from recorded control steps")
            item = {"episode": episode + 1, "case_id": case_id, "seed": seed, "init_state_index": init_index,
                "reward": reward_sum, "steps": steps, "success": success, "native_success": success,
                "terminated": terminated, "truncated": truncated, "outcome": outcome, "policy_error": error,
                "reference_state_sha256": reference_hash, "warmup_control_steps": protocol["warmup_steps"],
                "warmup_simulation_time_seconds": warmup_seconds, "state_after_warmup_sha256": warmup_state_hash,
                "success_after_warmup": success_after_warmup, "simulation_duration_seconds": sim_time}
            episodes.append(item)
            if rendering:
                media.end_episode()
            emit("episode", **item)
    finally:
        try:
            if env is not None:
                env.close()
        finally:
            try:
                client.close()
            finally:
                if trace is not None:
                    trace.close()
    forbidden = ("local_platform.policy_adapter", "local_platform.vla.pi05", "local_platform.vla.groot17", "local_platform.vla.oft", "safetensors")
    if any(name in sys.modules for name in forbidden):
        raise RuntimeError("Environment process unexpectedly imported model loading code")
    if trace_rows != sum(item["steps"] for item in episodes):
        raise RuntimeError("Executed action trace does not cover all native control steps")
    trace_partial.replace(trace_path)
    fixed = policy_config["model_identity"]
    versions = {name: importlib.metadata.version(name) for name in
                ("libero", "gym", "robosuite", "mujoco", "numpy")}
    details = {"model_id": spec["model_id"], "model_manifest_sha256": fixed["model_manifest_sha256"],
        "weights_sha256": fixed["weights_sha256"], "protocol_sha256": fixed["protocol_sha256"],
        "evaluation_protocol": protocol, "policy_epoch": policy_config["scope"]["policy_epoch"],
        "policy_binding": policy_config["binding"], "inference_mode": "REMOTE_GRPC",
        "policy_validation": policy_config.get("validation"),
        "policy_process_separation": True, "environment_pid": os.getpid(),
        "prediction_compute_ns_total": prediction_ns,
        "action_trace": {"file": trace_path.name, "schema": "libero-executed-actions.v1",
            "rows": trace_rows, "size_bytes": trace_bytes, "sha256": trace_digest.hexdigest(),
            "state_fields": ["eef_x", "eef_y", "eef_z", "eef_qx", "eef_qy", "eef_qz", "eef_qw", "gripper_qpos_0", "gripper_qpos_1"],
            "scope": "Executed policy commands and resulting state; excludes warmup and unexecuted predictions"},
        "policy_error_cases": sum(item["outcome"] == "POLICY_ERROR" for item in episodes),
        "success_definition": protocol["success_definition"], "case_coverage": len(episodes) / protocol["episodes"],
        "suite": "libero_10", "native_task_index": task_index, "native_task_name": task.name,
        "language_instruction": task.language, "source": identity, "reference_initial_state_count": len(initial_states),
        "bddl_file": str(bddl_file), "bddl_sha256": native._sha256(bddl_file),
        "init_state_file": str(init_file), "init_state_file_sha256": native._sha256(init_file),
        "robot": "Panda", "controller": "OSC_POSE", "control_frequency_hz": protocol["control_frequency_hz"],
        "physics_time_step_seconds": physics_dt, "warmup_control_steps": protocol["warmup_steps"],
        "warmup_action": protocol["warmup_action"], "cameras": ["agentview", "robot0_eye_in_hand"],
        "camera_height": 256, "camera_width": 256, "render_backend": "MuJoCo EGL",
        "policy_image_convention": "unmodified raw OpenGL RGB rows; each official model adapter owns preprocessing",
        "video_image_convention": "vertical flip matching native LIBERO VideoWriter" if rendering else None,
        "time_origin": "After ten open-gripper warmup steps; only subsequent native rewards and actions are scored.",
        "trajectory_fields": ["eef_x", "eef_y", "eef_z", "eef_qx", "eef_qy", "eef_qz", "eef_qw", "gripper_qpos_0"]}
    return episodes, trajectory, versions, details
