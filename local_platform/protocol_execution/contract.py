"""Read-only execution admission for the separately versioned LIBERO case plan."""
from __future__ import annotations

import math
import hashlib
import struct

from local_platform.evaluation_protocols import get_protocol, verify_plan
from local_platform.evaluation_protocols.catalog import digest
from local_platform.integration.bindings import validate_binding, digest as binding_digest

PROFILE = "libero-full130-platform-adapter.v2"
REFERENCE_PROFILE = "libero-full130-reference.v1"
BENCHMARK_PROFILE = "libero-benchmark-default.v1"
SUPPORTED_PROTOCOLS = (BENCHMARK_PROFILE, REFERENCE_PROFILE, PROFILE)
REFERENCE_SOURCE_FILES = {
    "libero/lifelong/main.py": "90bf55a80edaf13856615d5483cbb6ad6f4973bce4dc2ca8915a956bf52841b2",
    "libero/lifelong/evaluate.py": "84dea8f168406884e460acd5df9d2dcab5802e297b9a7b4333a5c17fcb24b50f",
    "libero/lifelong/metric.py": "4fe37407f23cd9c1ceb4c93670f308d2fed6d34b2c2139d86123702c849cabcb",
    "libero/configs/eval/default.yaml": "e9775e56a15317666ee8248f7e9d59072b9469c0f7346dc3ed496484657c6bcd",
    "libero/configs/data/default.yaml": "6420503737cc6bff439f43dec5120c73fa285b9307cc58f27ba7b5c643184fef",
    "libero/libero/envs/venv.py": "a970353a592190152f313424738b05457f8e10cbafc7303c756b85aa9425d1e7",
}
REQUEST_SCHEMA = "libero-protocol-execution-request.v1"
RESULT_SCHEMA = "libero-protocol-execution-result.v1"
MAX_REQUEST_BYTES = 64 * 1024**2
MAX_RESULT_BYTES = 2 * 1024**2


def configuration_conditions(profile_id):
    if profile_id not in SUPPORTED_PROTOCOLS:
        raise ValueError("Only the pinned LIBERO reference and platform adapter profiles can execute")
    reference = profile_id in (REFERENCE_PROFILE, BENCHMARK_PROFILE)
    return {"robot_id": "Panda", "controller": "OSC_POSE", "warmup_steps": 5 if reference else 10,
            "warmup_action": [0.] * 6 + [0. if reference else -1.], "control_frequency_hz": 20,
            "max_time_seconds": None}


def reference_scope(profile_id):
    if profile_id == BENCHMARK_PROFILE:
        return {"reference_pipeline_conformance": "BENCHMARK_SERIAL_CONTRACT",
                "reference_adaptations": ["explicit_task_session_seed", "model_owned_observation_preprocessing"],
                "reference_entrypoint": "libero/lifelong/metric.py:evaluate_one_task_success",
                "reference_parallelism": "use_mp_false"}
    return {"reference_pipeline_conformance": "NOT_VERIFIED" if profile_id == REFERENCE_PROFILE else "N/A",
            "reference_adaptations": ["per_case_policy_and_environment_seed", "post_warmup_observation",
                                      "serial_per_case_policy_reset", "native_camera_256_vs_reference_default_128"]
                                      if profile_id == REFERENCE_PROFILE else []}


def seed_binding(case, profile_id, reference_seed=None):
    """Bind explicit reference configuration seeds without rewriting saved cases."""
    configuration_conditions(profile_id)
    if reference_seed is not None and (type(reference_seed) is not int or not 0 <= reference_seed < 2**31):
        raise ValueError("Reference seed must be an explicit integer in [0,2147483647]")
    if profile_id in (REFERENCE_PROFILE, BENCHMARK_PROFILE):
        seed = case["eval_seed"]
        if seed is not None and reference_seed is not None and seed != reference_seed:
            raise ValueError("Explicit reference seed conflicts with the frozen evaluation seed")
        seed = reference_seed if seed is None else seed
        rule = ("task_session_seed_once" if profile_id == BENCHMARK_PROFILE
                else "explicit_reference_seed_per_serial_case")
    else:
        if reference_seed is not None:
            raise ValueError("Reference seed is only supported by the LIBERO reference profile")
        seed, rule = case["policy_seed"], "frozen_case_policy_seed"
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("An explicit frozen reference/model policy seed is required")
    return {"rule": rule, "policy_seed": seed, "reference_seed": reference_seed,
            "frozen_policy_seed": case["policy_seed"], "frozen_eval_seed": case["eval_seed"]}


def execution_conditions(case, configuration, profile_id=PROFILE, reference_seed=None):
    expected = configuration_conditions(profile_id)
    for key, value in expected.items():
        if configuration.get(key) != value:
            raise ValueError(f"Execution requires native {key}={value!r}; frozen conditions differ")
    if case["scenario"]["resolution"] != "saved_state_reference":
        raise ValueError("Execution requires an identified saved initial state")
    if any(item["code"] == "missing_dependency" for item in case["blockers"]):
        raise ValueError("Frozen case has unresolved dependency blockers")
    return {"profile_id": profile_id, "protocol_sha256": case["protocol_sha256"],
            "configuration_sha256": case["configuration_sha256"], "case_id": case["case_id"],
            "seed_binding": seed_binding(case, profile_id, reference_seed),
            "warmup_scored": False, "success_after_warmup_scored": profile_id == PROFILE,
            **reference_scope(profile_id)}


def validate_warmup_evidence(metadata, configuration):
    """Verify actual native wait transitions, separately from scored actions."""
    count = configuration["warmup_steps"]
    transitions = metadata.get("warmup_transitions")
    duration = metadata.get("warmup_simulation_time_seconds")
    if (type(metadata.get("warmup_control_steps")) is not int or metadata["warmup_control_steps"] != count
            or not isinstance(transitions, list) or len(transitions) != count
            or type(duration) not in (int, float) or not math.isfinite(duration)
            or not math.isclose(duration, count / configuration["control_frequency_hz"], abs_tol=1e-6)):
        raise ValueError("Native warmup count or simulation duration differs from the frozen case")
    previous = 0.
    for index, transition in enumerate(transitions, 1):
        elapsed = transition.get("simulation_time_seconds")
        if (transition.get("step") != index or transition.get("action") != configuration["warmup_action"]
                or type(transition.get("native_done")) is not bool
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed <= previous
                or not math.isclose(elapsed, index / configuration["control_frequency_hz"], abs_tol=1e-6)):
            raise ValueError("Native warmup action or transition differs from the frozen case")
        previous = elapsed


def validate_reference_states(metadata):
    for name in ("restored_full_state", "initial_full_state"):
        snapshot = metadata.get(name, {})
        values = snapshot.get("values")
        if (not isinstance(values, list) or not 0 < len(values) <= 16384 or snapshot.get("dtype") != "<f8"
                or snapshot.get("shape") != [len(values)]
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in values)
                or hashlib.sha256(struct.pack(f"<{len(values)}d", *values)).hexdigest() != snapshot.get("sha256")):
            raise ValueError("Reference full-state readback or digest is invalid")
    if (metadata["restored_full_state"]["sha256"] != metadata.get("reference_state_sha256")
            or metadata["restored_full_state"]["shape"] != metadata["initial_full_state"]["shape"]):
        raise ValueError("Restored full state differs from the frozen reference vector")


def select_case(plan, case_id, reference_seed=None):
    """Reconstruct the frozen plan; execution never invents a case or policy seed."""
    verify_plan(plan)
    profile = plan["protocol"]["id"]
    configuration_conditions(profile)
    matches = [case for case in plan["cases"] if case["case_id"] == case_id]
    if len(matches) != 1:
        raise ValueError("Execution must select exactly one frozen case")
    case = matches[0]
    config = next(item for item in plan["configurations"] if item["id"] == case["configuration_id"])
    execution_conditions(case, config, profile, reference_seed)
    return case, config, get_protocol(profile, expected_sha256=plan["protocol"]["sha256"])


def validate_policy(config, case, configuration, profile_id=PROFILE, reference_seed=None):
    """The old policy service receives one case without controlling case expansion."""
    integration = validate_binding(config["integration_plan"], require_current=True)
    fixed, binding = config["model_identity"], config["binding"]
    protocol = fixed["protocol"]
    conditions = execution_conditions(case, configuration, profile_id, reference_seed)
    if (fixed.get("integration_plan") != integration or fixed.get("protocol_sha256") != binding_digest(protocol)
            or protocol.get("integration_plan_sha256") != integration["sha256"]):
        raise ValueError("Frozen model, integration and policy protocol identities differ")
    for key, expected in {"benchmark_id": "libero", "task_id": case["task_id"], "backend_id": "mujoco",
            "episodes": 1, "max_steps": configuration["max_steps"], "seed": conditions["seed_binding"]["policy_seed"],
            "init_state_index": case["scenario"]["init_state_index"],
            "initial_state_indices": [case["scenario"]["init_state_index"]], "warmup_steps": configuration["warmup_steps"],
            "warmup_action": configuration["warmup_action"], "control_frequency_hz": 20,
            "protocol_execution": conditions,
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
            or binding.get("policy_adapter_release_id") != (integration["release_id"] if integration.get("schema_version") == "physical-policy-binding.v1" else integration["algorithm"])):
        raise ValueError("Policy model or native embodiment differs from the frozen case binding")
    if profile_id == BENCHMARK_PROFILE:
        from local_platform.vla.benchmark_policy import configuration as benchmark_policy_configuration
        expected = benchmark_policy_configuration({"evaluation_protocol": protocol,
            "evaluation_protocol_sha256": fixed["protocol_sha256"], "integration_plan": integration,
            "max_contexts": 1, "binding": binding})
        if config.get("benchmark_policy") != expected:
            raise ValueError("Policy ready evidence does not match the benchmark task lifecycle")
        from .rng_evidence import ready_evidence
        if config.get("benchmark_rng_checkpoint") != ready_evidence(config, config.get("benchmark_rng_directory"), config.get("benchmark_rng_restore")):
            raise ValueError("Policy ready evidence does not match the benchmark RNG checkpoint contract")
    return integration, protocol
