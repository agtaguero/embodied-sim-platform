"""Frozen, model-independent evaluation loop for the native benchmark adapters."""
from __future__ import annotations

import hashlib
from importlib import import_module
import json
import math
import os
from pathlib import Path
import sys

from local_platform.evaluation.limits import MAX_ACTION_TRACE_BYTES


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def rpc_episode_id(case_id):
    """Keep readable case names in reports while respecting RPC identity bounds."""
    return "case-" + hashlib.sha256(case_id.encode("utf-8")).hexdigest()


def _validate_protocol(spec, policy_config):
    from local_platform.integration.bindings import digest, validate_binding
    plan = validate_binding(policy_config["integration_plan"], require_current=True)
    fixed = policy_config["model_identity"]
    if _canonical(fixed.get("integration_plan")) != _canonical(plan):
        raise ValueError("Frozen model identity differs from the integration plan")
    protocol = fixed["protocol"]
    if fixed["protocol_sha256"] != digest(protocol):
        raise ValueError("Frozen evaluation protocol hash differs from its contents")
    if protocol.get("integration_plan_sha256") != plan["sha256"]:
        raise ValueError("Frozen protocol differs from the integration plan")
    if (protocol.get("io_profile_id") != plan["input_profile"]
            or protocol.get("output_profile_id") != plan["output_profile"]
            or protocol.get("timing_mode") != plan["timing_mode"]):
        raise ValueError("Frozen protocol IO or timing differs from the integration plan")
    if protocol.get("environment_options", {}) != plan.get("environment_options", {}):
        raise ValueError("Frozen environment options differ from the integration plan")
    environment_keys = ("dataset_split", "robotwin_task_config", "simpler_preset", "simulation_backend", "observation_mode")
    if {key: spec[key] for key in environment_keys if spec.get(key) is not None} != plan.get("environment_options", {}):
        raise ValueError("Evaluation environment options differ from the frozen integration plan")
    for key in ("robot_id", "control_mode", "controlled_arm"):
        if spec.get(key) is not None and spec[key] != plan[key]:
            raise ValueError(f"Evaluation {key} differs from the frozen integration plan")
    for key in ("benchmark", "task", "backend"):
        if spec.get(key) != protocol.get(key + "_id"):
            raise ValueError(f"Evaluation {key} differs from the frozen protocol")
    for key in ("benchmark_id", "task_id"):
        if plan.get(key) != protocol.get(key):
            raise ValueError(f"Integration {key} differs from the frozen protocol")
    for key in ("episodes", "max_steps", "seed"):
        if type(spec.get(key)) is not int or spec[key] != protocol.get(key):
            raise ValueError(f"Evaluation {key} differs from the frozen protocol")
    if protocol.get("benchmark_id") == "libero":
        if type(spec.get("init_state_index")) is not int or spec["init_state_index"] != protocol.get("init_state_index"):
            raise ValueError("LIBERO initial state differs from the frozen protocol")
        if protocol.get("initial_state_indices") != list(range(spec["init_state_index"], spec["init_state_index"] + spec["episodes"])):
            raise ValueError("LIBERO reference case indices differ from the frozen protocol")
    if (spec.get("policy") != "registered_model" or policy_config["binding"].get("model_id") != spec.get("model_id")
            or plan.get("model_id") != spec.get("model_id")):
        raise ValueError("Evaluation requires its frozen registered model")
    if plan["benchmark_id"] != "libero" and plan["execution_horizon"] != 1:
        raise ValueError("Transferred policies require a fresh observation after every native command")
    return plan, protocol


# Benchmark adapter modules selected by id at run time; the run identity seeds each one.
ADAPTER_CLASSES = {"libero": "LiberoAdapter", "maniskill": "ManiSkillAdapter", "simpler": "SimplerAdapter",
                   "robocasa": "RoboCasaAdapter", "robotwin": "RoboTwinAdapter"}


def create_adapter(spec, plan, protocol, output_dir):
    from local_platform.native.allocated_resources import configure_worker
    name = spec["benchmark"]
    configure_worker("egl" if name in {"libero", "robocasa"} else "sapien")
    module = import_module("local_platform.benchmarks." + name)
    return getattr(module, ADAPTER_CLASSES[name])(spec, plan, protocol, output_dir)


def run(spec, emit, record, policy_config, media=None, *, output_dir, source_path=None):
    """Run only native observations, commands and success, through policy RPC v2.

    A control step is one completed native command. In a trajectory-driven
    simulator it can contain many physics steps; its native elapsed time is
    recorded rather than inferred from the source model's training frequency.
    """
    import numpy as np
    from local_platform.integration.bindings import OUTPUT_PROFILE
    from local_platform.integration.schema import jsonable as _json_value, validate_action, validate_observation
    from local_platform.models.policy_client import PolicyClientV2, PolicyError

    plan, protocol = _validate_protocol(spec, policy_config)
    spec = dict(spec)
    if source_path is not None:
        spec["source_path"] = source_path
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    trace_path, partial = output_dir / "policy-actions.jsonl", output_dir / ".policy-actions.partial"
    if trace_path.exists() or partial.exists():
        raise RuntimeError("An action trace already exists for this run")
    client = PolicyClientV2(policy_config["endpoint"], policy_config["scope"], policy_config["binding"],
                            policy_config["token"], plan)
    adapter = trace = None
    episodes, trajectory = [], []
    trace_rows = trace_bytes = prediction_ns = 0
    trace_digest = hashlib.sha256()
    rendering = media is not None and media.enabled

    def capture(step, simulation_time):
        if rendering and media.should_capture(simulation_time):
            media.capture(adapter.frame(), step=step, simulation_time=simulation_time)

    try:
        trace = partial.open("x", encoding="utf-8")
        client.describe()
        adapter = create_adapter(spec, plan, protocol, output_dir)
        emit("log", level="info", message=f"Native {spec['benchmark']}: {spec['task']}; isolated policy RPC v2; {plan['timing_mode']}")
        for episode in range(protocol["episodes"]):
            seed = protocol["seed"] + episode
            case_id = f"{spec['benchmark']}:{spec['task']}:episode-{episode + 1}:seed-{seed}"
            if spec["benchmark"] == "libero":
                case_id += f":init-{protocol['initial_state_indices'][episode]}"
            episode_id = rpc_episode_id(case_id)
            obs = adapter.reset(seed, episode)
            record(trajectory, episode, 0, adapter.state())
            if rendering:
                media.start_episode(episode + 1)
                capture(0, 0.)
            context_id = client.open_episode("env-0", episode_id, policy_seed=seed)
            success = bool(adapter.episode_metadata.get("success_after_warmup", False))
            success_at_end, terminated, truncated = success, success, False
            reward_sum, sim_time, steps, physics_steps = 0., 0., 0, 0
            outcome, error = "TASK_FAILURE", None
            try:
                for sequence in range(1, protocol["max_steps"] + 1):
                    if success and adapter.stop_on_success:
                        break
                    model_obs = validate_observation(obs)
                    instruction = obs.get("instruction") or spec["task"]
                    try:
                        prediction = client.act_observation(context_id, "env-0", episode_id, sequence,
                            model_obs, instruction=instruction, task_id=spec["task"], rpc_timeout=10., recovery_timeout=300.)
                    except PolicyError as exc:
                        if exc.code != "POLICY_ERROR" or exc.accepted is not True:
                            raise
                        outcome, error = "POLICY_ERROR", str(exc)
                        break
                    if prediction.action_profile != OUTPUT_PROFILE:
                        raise RuntimeError("Policy action differs from the semantic output profile")
                    command = validate_action(prediction.action)
                    period = 1. / plan["source_control_frequency_hz"]
                    if not math.isclose(command["sample_period_s"], period, rel_tol=0., abs_tol=1e-9):
                        raise RuntimeError("Policy action sample period differs from the frozen physical IO contract")
                    result = adapter.step(command)
                    native_action = np.asarray(result.command)
                    if native_action.ndim != 1 or not np.isfinite(native_action).all():
                        raise RuntimeError("Native controller returned an invalid executed command")
                    if not math.isfinite(result.reward) or not math.isfinite(result.simulation_time) or result.simulation_time <= sim_time:
                        raise RuntimeError("Native command did not advance finite simulation time or returned invalid reward")
                    if result.physics_steps is not None and (type(result.physics_steps) is not int or result.physics_steps <= physics_steps):
                        raise RuntimeError("Native command did not advance physical steps")
                    physics_steps = result.physics_steps if result.physics_steps is not None else physics_steps
                    prediction_ns += prediction.prediction_compute_ns
                    steps += 1
                    reward_sum += float(result.reward)
                    success_at_end = bool(result.success)
                    success = success or success_at_end
                    terminated = bool(result.terminated) or (success and adapter.stop_on_success)
                    truncated = bool(result.truncated)
                    sim_time = float(result.simulation_time)
                    obs = adapter.observation()
                    state = adapter.state()
                    entry = {"episode": episode + 1, "case_id": case_id, "rpc_episode_id": episode_id, "step": steps,
                        "inference_seq": prediction.inference_seq, "observation_payload_sha256": prediction.payload_sha256,
                        "semantic_action": _json_value(command), "action": native_action.tolist(),
                        "conversion_diagnostics": _json_value(result.info or {}),
                        "chunk_id": prediction.chunk_id, "chunk_offset": prediction.chunk_offset,
                        "prediction_horizon": prediction.prediction_horizon, "execution_horizon": prediction.execution_horizon,
                        "prediction_compute_ns": prediction.prediction_compute_ns,
                        "simulation_time_seconds": sim_time, "physics_steps": result.physics_steps,
                        "reward": float(result.reward), "native_success": success_at_end,
                        "native_done": bool(result.terminated), "native_truncated": bool(result.truncated),
                        "native_info": result.info or {}, "state_after": state.tolist()}
                    if isinstance(command.get("source"), dict) and "values" in command["source"]:
                        entry["source_action"] = _json_value(command["source"]["values"])
                    entry = _json_value(entry)
                    encoded = (_canonical(entry) + "\n").encode("utf-8")
                    trace_bytes += len(encoded)
                    if trace_bytes > MAX_ACTION_TRACE_BYTES:
                        raise RuntimeError("Action trace exceeded its bounded artifact budget")
                    trace.write(encoded.decode("utf-8"))
                    trace.flush()
                    trace_digest.update(encoded)
                    trace_rows += 1
                    record(trajectory, episode, steps, state)
                    capture(steps, sim_time)
                    if steps % 20 == 0 or terminated or truncated:
                        emit("progress", episode=episode + 1, episodes=protocol["episodes"], step=steps,
                            max_steps=protocol["max_steps"], reward=reward_sum,
                            progress=(episode + steps / protocol["max_steps"]) / protocol["episodes"])
                    if terminated or truncated:
                        break
                if outcome != "POLICY_ERROR":
                    outcome = "SUCCESS" if success else "TASK_FAILURE"
                    truncated = truncated or (steps == protocol["max_steps"] and not terminated)
            finally:
                client.close_episode(context_id, "env-0", episode_id)
            item = {"episode": episode + 1, "case_id": case_id, "rpc_episode_id": episode_id, "seed": seed, "reward": reward_sum,
                "steps": steps, "success": success if outcome != "POLICY_ERROR" else False,
                "native_success": success, "success_at_end": success_at_end,
                "terminated": terminated, "truncated": truncated, "outcome": outcome, "policy_error": error,
                "simulation_duration_seconds": sim_time, "physics_steps": physics_steps, **adapter.episode_metadata}
            episodes.append(item)
            if rendering:
                media.end_episode()
            emit("episode", **item)
    finally:
        try:
            if adapter is not None:
                adapter.close()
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
        raise RuntimeError("Executed action trace does not cover all native commands")
    partial.replace(trace_path)
    fixed = policy_config["model_identity"]
    details = {**adapter.details, "model_id": spec["model_id"], "model_manifest_sha256": fixed["model_manifest_sha256"],
        "weights_sha256": fixed["weights_sha256"], "integration_plan": plan, "integration_plan_sha256": plan["sha256"],
        "protocol_sha256": fixed["protocol_sha256"], "evaluation_protocol": protocol,
        "policy_epoch": policy_config["scope"]["policy_epoch"], "policy_binding": policy_config["binding"],
        "inference_mode": "REMOTE_GRPC", "policy_validation": policy_config.get("validation"),
        "policy_process_separation": True, "environment_pid": os.getpid(), "prediction_compute_ns_total": prediction_ns,
        "action_trace": {"file": trace_path.name, "schema": "model-executed-actions.v3", "row_count": trace_rows,
            "rows": trace_rows, "size_bytes": trace_bytes, "sha256": trace_digest.hexdigest(),
            "state_fields": ["eef_x", "eef_y", "eef_z", "eef_qx", "eef_qy", "eef_qz", "eef_qw", "gripper_open"],
            "scope": "Executed native commands and semantic actions; source outputs are diagnostic only; physics steps and native elapsed time are separate"},
        "policy_error_cases": sum(item["outcome"] == "POLICY_ERROR" for item in episodes),
        "case_coverage": len(episodes) / protocol["episodes"], "eligible_for_comparison": True,
        "comparison_scope": "experimental_transfer", "trajectory_fields":
            ["eef_x", "eef_y", "eef_z", "eef_qx", "eef_qy", "eef_qz", "eef_qw", "gripper_open"]}
    return episodes, trajectory, adapter.versions, details
