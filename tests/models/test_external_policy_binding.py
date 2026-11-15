"""External declarations and physical bindings; no model or simulator execution."""
import copy
import hashlib
import json

import pytest

from local_platform.integration import make_evaluation_protocol, resolve_binding, validate_binding
from local_platform.integration.bindings import PHYSICAL_SCHEMA_VERSION, digest
from local_platform.integration.external_bindings import descriptor_digest, validate_descriptor


def external_model():
    descriptor = {"schema_version": "external-policy-model.v1", "algorithm": "user-robot-policy",
        "release_id": "user-robot-policy-release-3", "weights_sha256": "a" * 64,
        "input_profile": "robot-observation-v1", "output_profile": "robot-action-v1",
        "prediction_horizon": 4, "execution_horizon": 2, "targets": ["libero-panda-osc-v1"],
        "weights_attestation": "provider_declared", "provenance": {"source": "用户声明的训练来源"}}
    return {"id": "mv_test_external", "model_kind": "external_policy_v2", "algorithm": descriptor["algorithm"],
            "status": "READY", "descriptor": descriptor, "content_sha256": descriptor_digest(descriptor)}


def libero_task():
    return {"id": "test-task", "benchmark_id": "libero", "suite": "libero_10"}


def rehash(plan):
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})


def test_external_binding_uses_declared_algorithm_and_native_physics_without_checkpoint_mapping(monkeypatch):
    def unexpected(*args):
        raise AssertionError("External binding must never consult a checkpoint mapping")
    monkeypatch.setattr("local_platform.integration.bindings._semantic_mapping", unexpected)
    model = external_model()
    plan = resolve_binding(model, libero_task())
    assert plan["schema_version"] == PHYSICAL_SCHEMA_VERSION and plan["runnable"]
    assert plan["algorithm"] == "user-robot-policy"
    assert plan["model_descriptor_sha256"] == model["content_sha256"]
    assert not {"checkpoint_profile", "observation_mapping", "action_mapping"} & plan.keys()
    from local_platform.benchmarks.libero import LiberoAdapter
    assert plan["target"]["frame"] == LiberoAdapter.action_frame
    assert plan["target"]["reference_point"] == LiberoAdapter.reference_point
    assert validate_binding(plan, require_current=True) == plan
    protocol = make_evaluation_protocol(model, libero_task(), {"episodes": 2, "init_state_index": 3}, plan)
    assert protocol["initial_state_indices"] == [3, 4]
    assert protocol["max_steps"] == 520 and protocol["control_frequency_hz"] == 20
    assert protocol["model_provenance"]["weights_attestation"] == "provider_declared"
    assert "External policy" in protocol["note"] and "not independently attested" in protocol["note"]
    assert resolve_binding(model, libero_task()) == plan
    model["descriptor"]["provenance"]["source"] = "changed"
    assert plan["model_descriptor"]["provenance"]["source"] == "用户声明的训练来源"


def test_descriptor_hash_uses_same_canonical_json_as_existing_bindings():
    descriptor = external_model()["descriptor"]
    expected = hashlib.sha256(json.dumps(descriptor, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    assert descriptor_digest(descriptor) == expected == digest(descriptor)
    descriptor.pop("schema_version")
    descriptor.pop("weights_attestation")
    descriptor["algorithm"] = " user-robot-policy "
    assert descriptor_digest(descriptor) == expected
    assert "schema_version" not in descriptor


@pytest.mark.parametrize("field,value", [
    ("algorithm", ""), ("release_id", "x" * 129), ("weights_sha256", "A" * 64),
    ("prediction_horizon", True), ("prediction_horizon", 101), ("execution_horizon", 5),
    ("execution_horizon", 2.0), ("input_profile", "libero-model-input-v1"),
    ("output_profile", "libero-panda-osc-command-v1"), ("weights_attestation", "platform_verified"),
    ("targets", []), ("targets", ["libero-panda-osc-v1"] * 2), ("targets", "libero-panda-osc-v1"),
    ("adapter_factory", "arbitrary.module:factory"), ("provenance", {"hidden": "x"}),
    ("provenance", {"source": 123}), ("provenance", {"source": ""}), ("provenance", {"license": "x" * 501}),
])
def test_malformed_descriptors_rejected(field, value):
    descriptor = external_model()["descriptor"]
    descriptor[field] = value
    with pytest.raises(ValueError):
        validate_descriptor(descriptor)


@pytest.mark.parametrize("benchmark", ["maniskill", "simpler", "robocasa", "robotwin", "new-benchmark"])
def test_declared_future_targets_remain_incompatible_without_robot_substitution(benchmark):
    model = external_model()
    model["descriptor"]["targets"].append(benchmark + "-future-v1")
    model["content_sha256"] = descriptor_digest(model["descriptor"])
    plan = resolve_binding(model, {"id": "test", "benchmark_id": benchmark, "default_robot": "user-robot"},
                           {"robot_id": "explicit-robot", "control_mode": "explicit-controller", "controlled_arm": "left"})
    assert plan["compatibility"] == "INCOMPATIBLE" and not plan["runnable"]
    assert plan["robot_id"] == "explicit-robot" and plan["control_mode"] == "explicit-controller"
    assert plan["controlled_arm"] == "left" and plan["physical_target_id"] is None
    with pytest.raises(ValueError, match="not executable"):
        validate_binding(plan)


def test_declared_target_and_service_verification_are_both_required():
    model = external_model()
    model["descriptor"]["targets"] = ["future-target-v1"]
    model["content_sha256"] = descriptor_digest(model["descriptor"])
    assert resolve_binding(model, libero_task())["compatibility"] == "INCOMPATIBLE"
    model = external_model()
    model["status"] = "UNVERIFIED"
    plan = resolve_binding(model, libero_task())
    assert plan["compatibility"] == "DIRECT" and not plan["runnable"]
    with pytest.raises(ValueError, match="not executable"):
        make_evaluation_protocol(model, libero_task(), binding=plan)


@pytest.mark.parametrize("options", [{"robot_id": "panda"}, {"robot_id": "Fetch"},
    {"control_mode": "JOINT_POSITION"}, {"controlled_arm": "left"}, {"active_arm": "left"}])
def test_libero_does_not_override_an_explicit_robot_or_controller(options):
    with pytest.raises(ValueError, match="native Panda OSC_POSE"):
        resolve_binding(external_model(), libero_task(), options)


@pytest.mark.parametrize("field,value", [
    ("algorithm", "pi05-libero"), ("release_id", "changed"), ("weights_sha256", "b" * 64),
    ("execution_horizon", 1), ("prediction_horizon", True), ("source_control_frequency_hz", 10),
    ("timing_mode", "trajectory_command"), ("robot_id", "AnotherRobot"),
    ("physical_target_id", "future-target-v1"), ("checkpoint_profile", "libero-panda-checkpoint.v1"),
])
def test_rehashed_binding_changes_fail_frozen_descriptor_or_native_contract(field, value):
    plan = resolve_binding(external_model(), libero_task())
    plan[field] = value
    rehash(plan)
    with pytest.raises(ValueError):
        validate_binding(plan)


@pytest.mark.parametrize("field,value", [("frame", "robot_base"), ("reference_point", "invented_tcp"), ("active_arm", "left")])
def test_target_frame_reference_point_and_arm_are_exact(field, value):
    plan = resolve_binding(external_model(), libero_task())
    plan["target"][field] = value
    rehash(plan)
    with pytest.raises(ValueError, match="frame/reference point"):
        validate_binding(plan)


def test_protocol_refuses_old_frozen_release_even_after_consistent_rehash():
    model = external_model()
    plan = resolve_binding(model, libero_task())
    changed = copy.deepcopy(model)
    changed["descriptor"]["release_id"] = "another-release"
    changed["content_sha256"] = descriptor_digest(changed["descriptor"])
    with pytest.raises(ValueError, match="frozen descriptor/release"):
        make_evaluation_protocol(changed, libero_task(), binding=plan)
    plan["model_descriptor"]["release_id"] = "another-release"
    plan["release_id"] = "another-release"
    plan["model_descriptor_sha256"] = descriptor_digest(plan["model_descriptor"])
    rehash(plan)
    with pytest.raises(ValueError, match="frozen descriptor/release"):
        make_evaluation_protocol(model, libero_task(), binding=plan)
