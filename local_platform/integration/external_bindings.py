"""Physical IO bindings for explicitly declared external policy releases.

No checkpoint package or simulator is imported here. Declared targets only
become executable when this platform has an exact native physical contract.
"""
from __future__ import annotations

import copy
import json
import re

from .bindings import INPUT_PROFILE, OUTPUT_PROFILE, PHYSICAL_SCHEMA_VERSION, digest

DESCRIPTOR_SCHEMA_VERSION = "external-policy-model.v1"
MODEL_KIND = "external_policy_v2"
LIBERO_TARGET = "libero-panda-osc-v1"
LIBERO_REFERENCE_POINT = "gripper0_grip_site_position_robot0_right_hand_orientation"
LIBERO_SUITES = {"libero_spatial", "libero_object", "libero_goal", "libero_90", "libero_10"}
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DESCRIPTOR_FIELDS = {"schema_version", "algorithm", "release_id", "weights_sha256", "input_profile",
                      "output_profile", "prediction_horizon", "execution_horizon", "targets",
                      "weights_attestation", "provenance"}


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
        raise ValueError(f"{name} must contain 1..128 characters")
    return value.strip()


def validate_descriptor(descriptor):
    """Normalize a bounded declaration without treating it as verified weights."""
    if not isinstance(descriptor, dict) or set(descriptor) - _DESCRIPTOR_FIELDS:
        raise ValueError("Unknown external policy descriptor fields")
    result = copy.deepcopy(descriptor)
    result.setdefault("schema_version", DESCRIPTOR_SCHEMA_VERSION)
    result.setdefault("weights_attestation", "provider_declared")
    if result["schema_version"] != DESCRIPTOR_SCHEMA_VERSION:
        raise ValueError("Unknown external policy model descriptor schema")
    if result["weights_attestation"] != "provider_declared":
        raise ValueError("External weights must be explicitly provider_declared")
    for key in ("algorithm", "release_id"):
        result[key] = _text(result.get(key), key)
    weights = result.get("weights_sha256")
    if not isinstance(weights, str) or not _SHA256.fullmatch(weights):
        raise ValueError("weights_sha256 must be a SHA256 hex digest")
    if result.get("input_profile") != INPUT_PROFILE or result.get("output_profile") != OUTPUT_PROFILE:
        raise ValueError("External policies require canonical robot observation/action profiles")
    prediction, execution = result.get("prediction_horizon"), result.get("execution_horizon")
    if (type(prediction) is not int or type(execution) is not int
            or not 1 <= execution <= prediction <= 100):
        raise ValueError("External policy horizons require 1 <= execution <= prediction <= 100")
    targets = result.get("targets")
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 32
            or any(not isinstance(target, str) or not _IDENTIFIER.fullmatch(target) for target in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError("targets must contain 1..32 unique physical target identifiers")
    if result.get("provenance") is None:
        result.pop("provenance", None)
    else:
        provenance = result["provenance"]
        if not isinstance(provenance, dict) or set(provenance) - {"source", "license"}:
            raise ValueError("provenance only accepts source/license declarations")
        for key, maximum in (("source", 1000), ("license", 500)):
            if key in provenance and (not isinstance(provenance[key], str) or not 1 <= len(provenance[key]) <= maximum):
                raise ValueError(f"provenance {key} must be a string of 1..{maximum} characters")
    try:
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
        normalized = json.loads(encoded)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("External policy descriptor must contain finite JSON metadata") from exc
    if len(encoded.encode("utf-8")) > 16384:
        raise ValueError("External policy descriptor exceeds 16 KiB")
    return normalized


def descriptor_digest(descriptor):
    return digest(validate_descriptor(descriptor))


def validate_model_binding(model, plan):
    """Compare a frozen plan with the immutable registered release declaration."""
    descriptor = validate_descriptor(model.get("descriptor"))
    expected = descriptor_digest(descriptor)
    if (model.get("model_kind") != MODEL_KIND or model.get("id") != plan.get("model_id")
            or model.get("algorithm") != descriptor["algorithm"]
            or plan.get("algorithm") != descriptor["algorithm"]
            or model.get("content_sha256", expected) != expected
            or plan.get("model_descriptor_sha256") != expected
            or plan.get("model_descriptor") != descriptor
            or plan.get("release_id") != descriptor["release_id"]):
        raise ValueError("External policy model differs from its frozen descriptor/release binding")
    if model.get("status") != "READY":
        raise ValueError("External policy version has not passed its service verification")
    return plan


def resolve_physical_binding(model, benchmark_task, options=None):
    options, task = dict(options or {}), dict(benchmark_task)
    descriptor = validate_descriptor(model.get("descriptor"))
    descriptor_sha = descriptor_digest(descriptor)
    if model.get("algorithm") != descriptor["algorithm"] or model.get("content_sha256", descriptor_sha) != descriptor_sha:
        raise ValueError("External policy model differs from its declared descriptor")
    benchmark = options.get("benchmark_id") or task.get("benchmark_id")
    if task.get("benchmark_id") and benchmark != task["benchmark_id"]:
        raise ValueError("Requested benchmark differs from the selected task")
    robot, control = options.get("robot_id", task.get("default_robot")), options.get("control_mode")
    arm = options.get("controlled_arm", options.get("active_arm", "right"))
    if arm not in {"left", "right"}:
        raise ValueError("controlled_arm must be left or right")
    if options.get("arm_mode", "single_arm") != "single_arm":
        raise ValueError("Only isolated single-arm policy sessions are currently implemented")
    reasons, target_id = [], None
    if benchmark == "libero":
        if robot not in (None, "Panda") or control not in (None, "OSC_POSE") or arm != "right":
            raise ValueError("LIBERO uses its native Panda OSC_POSE controller and controlled_arm=right")
        robot, control, target_id = "Panda", "OSC_POSE", LIBERO_TARGET
        if task.get("suite") not in LIBERO_SUITES:
            reasons.append("未登记的 LIBERO 套件")
        if target_id not in descriptor["targets"]:
            reasons.append("外部模型未声明支持 LIBERO Panda OSC_POSE 物理接口")
    else:
        reasons.append("当前外部模型物理桥接仅实现 LIBERO Panda OSC_POSE；其他声明目标尚未实现")
    compatible = not reasons
    readiness = "NEEDS_PROBE" if compatible else "ADAPTER_PENDING"
    if model.get("status") != "READY":
        readiness = "ADAPTER_PENDING"
        reasons.append("外部模型版本尚未通过服务协议验证")
    if task.get("available") is False:
        readiness = "MISSING_ASSETS"
        reasons.append(task.get("reason") or "任务运行条件尚未就绪")
    if options.get("runtime_available") is False:
        readiness = "MISSING_RUNTIME"
        reasons.append("Benchmark 运行时尚未就绪")
    plan = dict(schema_version=PHYSICAL_SCHEMA_VERSION, model_id=model.get("id"),
                model_kind=MODEL_KIND, algorithm=descriptor["algorithm"],
                model_descriptor=descriptor, model_descriptor_sha256=descriptor_sha,
                release_id=descriptor["release_id"], weights_sha256=descriptor["weights_sha256"],
                weights_attestation="provider_declared", physical_target_id=target_id,
                benchmark_id=benchmark, task_id=task.get("id"), robot_id=robot, control_mode=control,
                controlled_arm=arm, compatibility="DIRECT" if compatible else "INCOMPATIBLE",
                readiness=readiness, reasons=reasons,
                notes=["直接传输物理 RobotObservation/RobotAction；权重摘要与来源由服务提供方声明"],
                runnable=compatible and readiness == "NEEDS_PROBE", input_profile=INPUT_PROFILE,
                output_profile=OUTPUT_PROFILE, source_control_frequency_hz=20,
                timing_mode="source_control_steps", chunk_owner="policy_runtime",
                execution_horizon=descriptor["execution_horizon"], prediction_horizon=descriptor["prediction_horizon"],
                uncommanded_actuators="hold", camera_fallback="none", network_downloads=False)
    plan["target"] = {key: plan[key] for key in ("benchmark_id", "task_id", "robot_id", "control_mode")}
    plan["target"].update(active_arm=arm, frame="world" if target_id else None,
                          reference_point=LIBERO_REFERENCE_POINT if target_id else None)
    plan["environment_options"] = {key: options[key] for key in
        ("robotwin_task_config", "dataset_split", "simpler_preset", "simulation_backend", "observation_mode")
        if options.get(key) is not None}
    plan["sha256"] = digest(plan)
    return plan


def validate_physical_binding(plan):
    if not isinstance(plan, dict) or plan.get("schema_version") != PHYSICAL_SCHEMA_VERSION:
        raise ValueError("Unknown physical integration binding schema")
    if plan.get("sha256") != digest({key: value for key, value in plan.items() if key != "sha256"}):
        raise ValueError("Integration binding contents differ from their SHA256")
    descriptor = validate_descriptor(plan.get("model_descriptor"))
    if (plan.get("model_descriptor") != descriptor or plan.get("model_descriptor_sha256") != descriptor_digest(descriptor)
            or plan.get("algorithm") != descriptor["algorithm"] or plan.get("release_id") != descriptor["release_id"]
            or plan.get("weights_sha256") != descriptor["weights_sha256"]
            or plan.get("weights_attestation") != "provider_declared" or plan.get("model_kind") != MODEL_KIND):
        raise ValueError("External binding differs from its frozen descriptor/release")
    if any(key in plan for key in ("checkpoint_profile", "observation_mapping", "action_mapping")):
        raise ValueError("Physical external binding cannot include checkpoint-private mappings")
    if (plan.get("compatibility") != "DIRECT" or plan.get("runnable") is not True
            or plan.get("readiness") not in {"READY", "NEEDS_PROBE"}):
        raise ValueError("Integration binding is not executable: " + "; ".join(plan.get("reasons", [])))
    if (plan.get("input_profile") != INPUT_PROFILE or plan.get("output_profile") != OUTPUT_PROFILE
            or plan.get("prediction_horizon") != descriptor["prediction_horizon"]
            or type(plan.get("prediction_horizon")) is not int
            or plan.get("execution_horizon") != descriptor["execution_horizon"]
            or type(plan.get("execution_horizon")) is not int):
        raise ValueError("External binding IO profiles/horizons differ from its descriptor")
    expected = {"benchmark_id": "libero", "robot_id": "Panda", "control_mode": "OSC_POSE", "controlled_arm": "right",
                "physical_target_id": LIBERO_TARGET, "chunk_owner": "policy_runtime",
                "source_control_frequency_hz": 20, "timing_mode": "source_control_steps",
                "uncommanded_actuators": "hold", "camera_fallback": "none", "network_downloads": False}
    if (any(plan.get(key) != value for key, value in expected.items()) or LIBERO_TARGET not in descriptor["targets"]):
        raise ValueError("External binding differs from the supported native physical target/timing contract")
    expected_target = {key: plan[key] for key in ("benchmark_id", "task_id", "robot_id", "control_mode")}
    expected_target.update(active_arm="right", frame="world", reference_point=LIBERO_REFERENCE_POINT)
    if plan.get("target") != expected_target:
        raise ValueError("External physical target frame/reference point differs from the native bridge")
    for key in ("model_id", "task_id"):
        _text(plan.get(key), key)
    if not isinstance(plan.get("environment_options"), dict):
        raise ValueError("External binding requires frozen environment options")
    return plan
