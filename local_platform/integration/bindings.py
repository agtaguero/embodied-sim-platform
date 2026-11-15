"""Versioned, deterministic bindings for the locally registered VLA checkpoints.

These checkpoints are registered only for LIBERO Panda. Other benchmarks use
their own matched checkpoints and native policy services.
"""
from __future__ import annotations

import hashlib
import json

INPUT_PROFILE = "robot-observation-v1"
OUTPUT_PROFILE = "robot-action-v1"
SCHEMA_VERSION = "algorithm-benchmark-binding.v2"
LEGACY_SCHEMA_VERSION = "algorithm-benchmark-binding.v1"
PHYSICAL_SCHEMA_VERSION = "physical-policy-binding.v1"
LEGACY_INPUT_PROFILE = "libero-model-input-v1"
LEGACY_OUTPUT_PROFILE = "libero-panda-osc-command-v1"
CHECKPOINT_PROFILE = "libero-panda-checkpoint.v1"
ALGORITHMS = {
    "pi05-libero": {"family": "pi05", "prediction_horizon": 10, "execution_horizon": 5},
    "groot17-libero10": {"family": "groot17", "prediction_horizon": 16, "execution_horizon": 8},
    "oft-libero10": {"family": "oft", "prediction_horizon": 8, "execution_horizon": 8},
}
BENCHMARKS = {"libero"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _semantic_mapping(benchmark, robot, arm):
    # This checkpoint-private module contains numerical conventions only; it
    # never loads model packages, weights, or a simulator in the control plane.
    from local_platform.integration.checkpoint_mapping import mapping_for_benchmark, action_mapping
    return mapping_for_benchmark(benchmark, robot, arm), action_mapping()


def _validate_semantic_mapping(plan):
    if plan.get("checkpoint_profile") != CHECKPOINT_PROFILE:
        raise ValueError("Unregistered checkpoint-private IO mapping")
    if plan["controlled_arm"] != "right":
        raise ValueError("This single-arm benchmark requires controlled_arm=right")
    observation, action = _semantic_mapping(plan["benchmark_id"], plan["robot_id"], plan["controlled_arm"])
    if plan.get("observation_mapping") != observation or plan.get("action_mapping") != action:
        raise ValueError("Frozen observation/action semantics differ from their registered mapping")
    if (plan.get("source_control_frequency_hz") != 1. / action["source_control_period_s"]
            or plan.get("camera_fallback") != observation["camera_fallback"]):
        raise ValueError("Binding timing or camera fallback differs from its registered mapping")
    target = plan["target"]
    if (target.get("frame") != observation["target_frame"]
            or target.get("reference_point") != observation["target_reference_point"]):
        raise ValueError("Target frame or reference point differs from its semantic mapping")


def validate_binding(plan, *, require_current=False):
    """Validate frozen plans; legacy plans are readable but cannot execute anew."""
    if isinstance(plan, dict) and plan.get("schema_version") == PHYSICAL_SCHEMA_VERSION:
        from .external_bindings import validate_physical_binding
        return validate_physical_binding(plan)
    if not isinstance(plan, dict) or plan.get("schema_version") not in {SCHEMA_VERSION, LEGACY_SCHEMA_VERSION}:
        raise ValueError("Unknown integration binding schema")
    current = plan["schema_version"] == SCHEMA_VERSION
    if require_current and not current:
        raise ValueError("Legacy integration plans are historical only; create a new semantic binding")
    if plan.get("sha256") != digest({k: v for k, v in plan.items() if k != "sha256"}):
        raise ValueError("Integration binding contents differ from their SHA256")
    expected_input, expected_output = (INPUT_PROFILE, OUTPUT_PROFILE) if current else (LEGACY_INPUT_PROFILE, LEGACY_OUTPUT_PROFILE)
    if (plan.get("input_profile") != expected_input or plan.get("output_profile") != expected_output
            or plan.get("algorithm") not in ALGORITHMS):
        raise ValueError("Unregistered input/output profile or algorithm")
    if plan.get("compatibility") == "INCOMPATIBLE" or not plan.get("runnable"):
        raise ValueError("Integration binding is not executable: " + "; ".join(plan.get("reasons", [])))
    if plan.get("benchmark_id") not in BENCHMARKS:
        raise ValueError("LIBERO checkpoints cannot execute retired cross-benchmark bindings")
    horizon = plan.get("execution_horizon")
    if type(horizon) is not int or not 1 <= horizon <= ALGORITHMS[plan["algorithm"]]["prediction_horizon"]:
        raise ValueError("Invalid integration execution horizon")
    if plan.get("prediction_horizon") != ALGORITHMS[plan["algorithm"]]["prediction_horizon"]:
        raise ValueError("Integration prediction horizon differs from its checkpoint adapter")
    if plan.get("chunk_owner") != "policy_runtime":
        raise ValueError("Unregistered action chunk owner")
    target = plan.get("target", {})
    for key in ("benchmark_id", "task_id", "robot_id", "control_mode"):
        if target.get(key) != plan.get(key):
            raise ValueError("Integration target differs from its binding")
    if target.get("active_arm") != plan.get("controlled_arm"):
        raise ValueError("Integration arm differs from its binding")
    if current:
        _validate_semantic_mapping(plan)
    return plan


def resolve_binding(model, benchmark_task, options=None):
    if model.get("model_kind") == "external_policy_v2":
        from .external_bindings import resolve_physical_binding
        return resolve_physical_binding(model, benchmark_task, options)
    options = dict(options or {})
    task = dict(benchmark_task)
    benchmark = options.get("benchmark_id") or task.get("benchmark_id")
    if task.get("benchmark_id") and benchmark != task["benchmark_id"]:
        raise ValueError("Requested benchmark differs from the selected task")
    if benchmark != "libero":
        raise ValueError("LIBERO checkpoints require LIBERO; use the benchmark-specific native policy service")
    algorithm = model.get("algorithm")
    known = ALGORITHMS.get(algorithm)
    notes, reasons = [], []
    level, readiness = "DIRECT", "NEEDS_PROBE"
    robot, control = "Panda", "OSC_POSE"
    arm = options.get("controlled_arm", options.get("active_arm", "right"))
    if arm not in {"left", "right"}:
        raise ValueError("controlled_arm must be left or right")
    if arm != "right":
        raise ValueError("This single-arm benchmark uses controlled_arm=right")
    if options.get("arm_mode", "single_arm") != "single_arm":
        raise ValueError("Only isolated single-arm policy sessions are currently implemented")
    if options.get("robot_id") not in (None, robot) or options.get("control_mode") not in (None, control):
        raise ValueError("LIBERO uses its native Panda OSC_POSE controller")
    if task.get("suite") not in {"libero_spatial", "libero_object", "libero_goal", "libero_90", "libero_10"}:
        level = "INCOMPATIBLE"
        reasons.append("未登记的 LIBERO 套件")
    if not known or model.get("model_kind") != "vision_language_action":
        level, readiness = "INCOMPATIBLE", "ADAPTER_PENDING"
        reasons.append("算法尚无已定义的本地输入输出适配器")
    if model.get("status") != "READY":
        readiness = "ADAPTER_PENDING"
        reasons.append("模型尚未注册成功，需先通过真实前向验证")
    if task.get("available") is False:
        readiness = "MISSING_ASSETS"
        reasons.append(task.get("reason") or "任务运行条件尚未就绪")
    if options.get("runtime_available") is False:
        readiness = "MISSING_RUNTIME"
        reasons.append("Benchmark 运行时尚未就绪")
    plan = dict(schema_version=SCHEMA_VERSION, model_id=model.get("id"), algorithm=algorithm,
                benchmark_id=benchmark, task_id=task.get("id"), robot_id=robot, control_mode=control,
                controlled_arm=arm, compatibility=level, readiness=readiness, reasons=reasons, notes=notes,
                runnable=level != "INCOMPATIBLE" and readiness in {"READY", "NEEDS_PROBE"},
                input_profile=INPUT_PROFILE, output_profile=OUTPUT_PROFILE,
                source_control_frequency_hz=20, timing_mode="source_control_steps", chunk_owner="policy_runtime",
                execution_horizon=known["execution_horizon"] if known else 1,
                prediction_horizon=known["prediction_horizon"] if known else 0,
                uncommanded_actuators="hold", camera_fallback="forbidden",
                image_size=[256, 256], network_downloads=False)
    plan["target"] = {key: plan[key] for key in ("benchmark_id", "task_id", "robot_id", "control_mode")}
    plan["target"]["active_arm"] = arm
    observation_mapping, action_mapping = _semantic_mapping(benchmark, robot, arm)
    plan.update(checkpoint_profile=CHECKPOINT_PROFILE, observation_mapping=observation_mapping,
                action_mapping=action_mapping, camera_fallback=observation_mapping["camera_fallback"])
    plan["target"].update(frame=observation_mapping["target_frame"],
                          reference_point=observation_mapping["target_reference_point"])
    plan["environment_options"] = {key: options[key] for key in
        ("robotwin_task_config", "dataset_split", "simpler_preset", "simulation_backend", "observation_mode")
        if options.get(key) is not None}
    plan["sha256"] = digest(plan)
    return plan


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
    return value


def make_evaluation_protocol(model, benchmark_task, options=None, binding=None):
    options = dict(options or {})
    plan = validate_binding(binding or resolve_binding(model, benchmark_task, options), require_current=True)
    if plan["model_id"] != model.get("id") or plan["algorithm"] != model.get("algorithm") or plan["task_id"] != benchmark_task.get("id"):
        raise ValueError("Evaluation model/task differs from the integration binding")
    external = plan["schema_version"] == PHYSICAL_SCHEMA_VERSION
    if external:
        from .external_bindings import validate_model_binding
        validate_model_binding(model, plan)
    benchmark = plan["benchmark_id"]
    episodes = _integer(options.get("episodes", 1), "episodes", 1, 50)
    seed = _integer(options.get("seed", 42), "seed", 0, 2**31 - episodes)
    default_steps = benchmark_task.get("max_episode_steps", 300)
    if benchmark == "libero":
        default_steps = {"libero_spatial": 220, "libero_object": 280, "libero_goal": 300,
                         "libero_10": 520, "libero_90": 400}[benchmark_task["suite"]]
    steps = _integer(default_steps if options.get("max_steps") is None else options["max_steps"], "max_steps", 1, 20000)
    result = dict(id=f"{benchmark}-bound-policy.v2", kind="NATIVE_PLATFORM_PROTOCOL",
                  benchmark_id=benchmark, task_id=plan["task_id"], suite=benchmark_task.get("suite", "default"),
                  backend_id="mujoco" if benchmark in {"libero", "robocasa"} else "sapien",
                  episodes=episodes, max_steps=steps, seed=seed, integration_plan_sha256=plan["sha256"],
                  io_profile_id=INPUT_PROFILE, output_profile_id=OUTPUT_PROFILE,
                  timing_mode=plan["timing_mode"], control_frequency_hz=20 if benchmark == "libero" else None,
                  warmup_steps=10 if benchmark == "libero" else 0,
                  success_definition="Native benchmark task success; no model-quality admission threshold",
                  note="Frozen local-weight integration experiment; not a published leaderboard reproduction.")
    if external:
        result.update(model_provenance={"kind": "external_policy_v2", "algorithm": plan["algorithm"],
                      "release_id": plan["release_id"], "descriptor_sha256": plan["model_descriptor_sha256"],
                      "weights_sha256": plan["weights_sha256"], "weights_attestation": "provider_declared"},
                      note="External policy experiment with provider-declared weights provenance; "
                           "not independently attested local weights or a published leaderboard reproduction.")
    if benchmark == "libero":
        initial = _integer(options.get("init_state_index", 0), "init_state_index", 0, 49)
        if initial + episodes > 50:
            raise ValueError("LIBERO cases exceed the 50 reference initial states")
        result.update(init_state_index=initial, initial_state_indices=list(range(initial, initial + episodes)),
                      warmup_action=[0., 0., 0., 0., 0., 0., -1.], metric="native_bddl_success")
    result["environment_options"] = plan["environment_options"]
    return result
