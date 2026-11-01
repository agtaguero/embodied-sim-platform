"""Read-only execution admission for the separately versioned LIBERO case plan."""
from __future__ import annotations

from local_platform.evaluation_protocols import get_protocol, verify_plan
from local_platform.evaluation_protocols.catalog import digest
from local_platform.integration.bindings import validate_binding, digest as binding_digest

PROFILE = "libero-full130-platform-adapter.v1"
REQUEST_SCHEMA = "libero-protocol-execution-request.v1"
RESULT_SCHEMA = "libero-protocol-execution-result.v1"
MAX_REQUEST_BYTES = 64 * 1024**2
MAX_RESULT_BYTES = 2 * 1024**2


def select_case(plan, case_id):
    """Reconstruct the frozen plan; execution never invents a case or policy seed."""
    verify_plan(plan)
    if plan["protocol"]["id"] != PROFILE or plan["classification"] != "custom":
        raise ValueError("Only the custom LIBERO platform adapter profile can execute; reference protocols remain BLOCKED")
    matches = [case for case in plan["cases"] if case["case_id"] == case_id]
    if len(matches) != 1:
        raise ValueError("Execution must select exactly one frozen case")
    case = matches[0]
    config = next(item for item in plan["configurations"] if item["id"] == case["configuration_id"])
    if (config["robot_id"] != "Panda" or config["controller"] != "OSC_POSE"
            or config["warmup_steps"] != 10 or config["warmup_action"] != [0., 0., 0., 0., 0., 0., -1.]
            or config["control_frequency_hz"] != 20 or config["max_time_seconds"] is not None):
        raise ValueError("Execution requires native Panda OSC_POSE at 20 Hz, ten open-gripper warmup steps, and no simulation time override")
    if type(case["policy_seed"]) is not int or not 0 <= case["policy_seed"] < 2**31:
        raise ValueError("An explicit frozen policy seed is required")
    if case["scenario"]["resolution"] != "saved_state_reference":
        raise ValueError("Execution requires an identified saved initial state")
    if any(item["code"] == "missing_dependency" for item in case["blockers"]):
        raise ValueError("Frozen case has unresolved dependency blockers")
    return case, config, get_protocol(PROFILE, expected_sha256=plan["protocol"]["sha256"])


def validate_policy(config, case, configuration):
    """The old policy service receives one case without controlling case expansion."""
    integration = validate_binding(config["integration_plan"], require_current=True)
    fixed, binding = config["model_identity"], config["binding"]
    protocol = fixed["protocol"]
    if (fixed.get("integration_plan") != integration or fixed.get("protocol_sha256") != binding_digest(protocol)
            or protocol.get("integration_plan_sha256") != integration["sha256"]):
        raise ValueError("Frozen model, integration and policy protocol identities differ")
    for key, expected in {"benchmark_id": "libero", "task_id": case["task_id"], "backend_id": "mujoco",
            "episodes": 1, "max_steps": configuration["max_steps"], "seed": case["policy_seed"],
            "init_state_index": case["scenario"]["init_state_index"],
            "initial_state_indices": [case["scenario"]["init_state_index"]], "warmup_steps": 10,
            "warmup_action": configuration["warmup_action"], "control_frequency_hz": 20,
            "io_profile_id": integration["input_profile"], "output_profile_id": integration["output_profile"],
            "timing_mode": integration["timing_mode"], "environment_options": integration["environment_options"]}.items():
        if protocol.get(key) != expected:
            raise ValueError(f"Policy protocol {key} differs from the frozen case")
    if (integration["benchmark_id"] != "libero" or integration["task_id"] != case["task_id"]
            or integration["robot_id"] != "Panda" or integration["control_mode"] != "OSC_POSE"
            or integration["controlled_arm"] != "right"
            or binding.get("model_id") != integration["model_id"] or fixed.get("model_id") != integration["model_id"]
            or binding.get("model_manifest_sha256") != fixed.get("model_manifest_sha256")
            or binding.get("io_profile_id") != integration["input_profile"]
            or binding.get("policy_adapter_release_id") != integration["algorithm"]):
        raise ValueError("Policy model or native embodiment differs from the frozen case binding")
    return integration, protocol
