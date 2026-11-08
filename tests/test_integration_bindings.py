"""Semantic compatibility and physical-unit bridges; no model weights loaded."""
import copy

import numpy as np
import pytest

from local_platform.integration import resolve_binding, make_evaluation_protocol, verify_binding
from local_platform.integration.processors import compose_delta_pose
from local_platform.integration.bindings import (digest, LEGACY_SCHEMA_VERSION, LEGACY_INPUT_PROFILE,
                                                LEGACY_OUTPUT_PROFILE, validate_binding)


def model(**changes):
    return dict(id="test-model", algorithm="pi05-libero", status="READY",
                model_kind="vision_language_action", **changes)


def task(benchmark="libero", **changes):
    return dict(benchmark_id=benchmark, id="test-task", suite="libero_10", max_episode_steps=400, **changes)


def legacy_plan():
    """The historical checkpoint-tensor bridge is not used by new evaluations."""
    plan = resolve_binding(model(), task())
    plan.update(schema_version=LEGACY_SCHEMA_VERSION, input_profile=LEGACY_INPUT_PROFILE,
                output_profile=LEGACY_OUTPUT_PROFILE)
    for key in ("checkpoint_profile", "observation_mapping", "action_mapping"):
        plan.pop(key)
    for key in ("frame", "reference_point"):
        plan["target"].pop(key)
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
    return plan


@pytest.mark.parametrize("benchmark", ["libero"])
def test_single_arm_bindings_cannot_select_an_unimplemented_left_arm(benchmark):
    native = task(benchmark)
    if benchmark == "libero": native["suite"] = "libero_10"
    if benchmark == "maniskill": native.update(supported_robots=["panda"], default_robot="panda")
    with pytest.raises(ValueError, match="single-arm benchmark"):
        resolve_binding(model(), native, {"controlled_arm": "left"})
    plan = resolve_binding(model(), native, {"controlled_arm": "right"})
    assert plan["controlled_arm"] == "right"
    plan["controlled_arm"] = plan["target"]["active_arm"] = "left"
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
    with pytest.raises(ValueError, match="single-arm benchmark"):
        verify_binding(plan)


def test_binding_freezes_semantics_and_rejects_tampering():
    plan = resolve_binding(model(), task())
    changed = copy.deepcopy(plan)
    changed["controlled_arm"] = "left"
    with pytest.raises(ValueError, match="SHA256"):
        verify_binding(changed)
    assert resolve_binding(model(), task()) == plan
    assert resolve_binding(model(), task(), {"runtime_available": False})["sha256"] != plan["sha256"]


def test_libero_all_suites_protocols_use_native_cases_and_known_horizons():
    for suite, horizon in [("libero_spatial", 220), ("libero_object", 280), ("libero_goal", 300), ("libero_90", 400), ("libero_10", 520)]:
        t = task("libero")
        t["suite"] = suite
        result = make_evaluation_protocol(model(), t, {"episodes": 3, "init_state_index": 7})
        assert result["max_steps"] == horizon and result["initial_state_indices"] == [7, 8, 9]
    with pytest.raises(ValueError, match="50 reference"):
        make_evaluation_protocol(model(), t, {"episodes": 2, "init_state_index": 49})


def test_pose_increment_respects_frame_and_quaternion_order():
    q = [0., 0., np.sin(np.pi/4), np.cos(np.pi/4)]
    world, _ = compose_delta_pose([0., 0., 0.], q, [1., 0., 0.], [0., 0., 0.], "world")
    local, rotation = compose_delta_pose([0., 0., 0.], q, [1., 0., 0.], [0., 0., np.pi/2], "local")
    np.testing.assert_allclose(world, [1., 0., 0.], atol=1e-6)
    np.testing.assert_allclose(local, [0., 1., 0.], atol=1e-6)
    np.testing.assert_allclose(abs(rotation[2]), 1., atol=1e-6)


def test_legacy_binding_can_be_read_but_cannot_start_new_evaluation():
    historical = legacy_plan()
    assert verify_binding(historical) == historical
    with pytest.raises(ValueError, match="historical"):
        validate_binding(historical, require_current=True)
    with pytest.raises(ValueError, match="historical"):
        make_evaluation_protocol(model(), task(), binding=historical)


def test_new_binding_freezes_generic_profiles_and_checkpoint_private_semantics():
    plan = resolve_binding(model(), task())
    assert plan["schema_version"] == "algorithm-benchmark-binding.v2"
    assert plan["input_profile"] == "robot-observation-v1" and plan["output_profile"] == "robot-action-v1"
    assert plan["checkpoint_profile"] == "libero-panda-checkpoint.v1"
    assert plan["observation_mapping"]["frame_strategy"] == "native_libero_world"
    assert plan["observation_mapping"]["image_resize"] == "native_256_exact"
    assert plan["target"]["reference_point"] == "gripper0_grip_site_position_robot0_right_hand_orientation"
    assert plan["action_mapping"]["gripper_kind"] == "gripper_direction"
    assert plan["action_mapping"]["gripper_positive"] == "close"


@pytest.mark.parametrize("mapping,field,value", [
    ("observation_mapping", "target_frame", "world_unknown"),
    ("observation_mapping", "target_reference_point", "wrong_tcp"),
    ("observation_mapping", "source_world_from_robot_base", np.eye(4).tolist()),
    ("observation_mapping", "image_resize", "stretch"),
    ("action_mapping", "gripper_positive", "open"),
    ("action_mapping", "source_translation_scale_m", .5),
])
def test_rehashed_mapping_changes_are_not_treated_as_registered_semantics(mapping, field, value):
    plan = resolve_binding(model(), task())
    plan[mapping][field] = value
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
    with pytest.raises(ValueError, match="registered mapping"):
        verify_binding(plan)


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
@pytest.mark.parametrize("benchmark", ["maniskill", "simpler", "robocasa", "robotwin", "robodojo"])
def test_libero_checkpoints_do_not_construct_cross_benchmark_bindings(algorithm, benchmark):
    candidate = model()
    candidate["algorithm"] = algorithm
    with pytest.raises(ValueError, match="LIBERO checkpoints require LIBERO"):
        resolve_binding(candidate, task(benchmark))


def test_rehashed_old_cross_benchmark_binding_cannot_execute():
    plan = resolve_binding(model(), task())
    plan["benchmark_id"] = plan["target"]["benchmark_id"] = "robotwin"
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
    with pytest.raises(ValueError, match="retired cross-benchmark"):
        validate_binding(plan, require_current=True)


def test_native_readiness_distinguishes_model_assets_and_runtime():
    plan = resolve_binding(model(), task(available=False, reason="missing object mesh"))
    assert plan["readiness"] == "MISSING_ASSETS" and plan["compatibility"] == "DIRECT"
    candidate = model()
    candidate["status"] = "VALIDATING"
    assert not resolve_binding(candidate, task())["runnable"]
    assert resolve_binding(model(), task(), {"runtime_available": False})["readiness"] == "MISSING_RUNTIME"
    with pytest.raises(ValueError, match="native Panda"):
        resolve_binding(model(), task(), {"robot_id": "widowx"})
