"""Semantic compatibility and physical-unit bridges; no model weights loaded."""
import copy

import numpy as np
import pytest

from local_platform.integration import resolve_binding, make_evaluation_protocol, verify_binding
from local_platform.integration.processors import encode_observation, decode_source_action, compose_delta_pose
from local_platform.integration.bindings import (digest, LEGACY_SCHEMA_VERSION, LEGACY_INPUT_PROFILE,
                                                LEGACY_OUTPUT_PROFILE, validate_binding)


def model(**changes):
    return dict(id="test-model", algorithm="pi05-libero", status="READY",
                model_kind="vision_language_action", **changes)


def task(benchmark="robotwin", **changes):
    return dict(benchmark_id=benchmark, id="test-task", suite="bimanual", max_episode_steps=400, **changes)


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


def test_training_domain_does_not_block_five_benchmarks():
    for benchmark in ("libero", "maniskill", "simpler", "robocasa", "robotwin"):
        t = task(benchmark)
        if benchmark == "libero":
            t["suite"] = "libero_90"
        if benchmark == "maniskill":
            t.update(supported_robots=["panda"], default_robot="panda")
        plan = resolve_binding(model(training={"domains": ["unrelated"]}), t)
        assert plan["runnable"] and plan["readiness"] == "NEEDS_PROBE"
        assert plan["execution_horizon"] == (5 if benchmark == "libero" else 1)
        verify_binding(plan)


@pytest.mark.parametrize("benchmark", ["libero", "maniskill", "simpler", "robocasa"])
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


def test_robotwin_retains_both_registered_arm_choices():
    for arm in ("left", "right"):
        plan = resolve_binding(model(), task(), {"controlled_arm": arm})
        assert plan["runnable"] and plan["controlled_arm"] == arm
        assert plan["target"]["reference_point"] == f"native_{arm}_ee_reference"


def test_true_incompatibility_is_separate_from_missing_adapter_and_assets():
    hand = task("maniskill", supported_robots=["dclaw"], default_robot="dclaw")
    plan = resolve_binding(model(), hand)
    assert plan["compatibility"] == "INCOMPATIBLE" and not plan["runnable"]
    unknown_arm = task("maniskill", supported_robots=["so100"], default_robot="so100")
    plan = resolve_binding(model(), unknown_arm)
    assert plan["compatibility"] != "INCOMPATIBLE" and plan["readiness"] == "ADAPTER_PENDING"
    plan = resolve_binding(model(), task(available=False, reason="missing object mesh"))
    assert plan["readiness"] == "MISSING_ASSETS" and plan["compatibility"] == "EXPERIMENTAL"
    pending = model()
    pending["status"] = "VALIDATING"
    assert not resolve_binding(pending, task())["runnable"]


def test_binding_freezes_semantics_and_rejects_tampering():
    plan = resolve_binding(model(), task())
    changed = copy.deepcopy(plan)
    changed["controlled_arm"] = "right"
    with pytest.raises(ValueError, match="SHA256"):
        verify_binding(changed)
    assert resolve_binding(model(), task()) == plan
    assert resolve_binding(model(), task(), {"controlled_arm": "right"})["sha256"] != plan["sha256"]


def test_environment_options_and_robot_choices_are_frozen_without_silent_override():
    native = task("simpler", native_id="PutEggplantInBasketScene-v0", prepackaged_config=True)
    plan = resolve_binding(model(), native)
    assert plan["robot_id"] == "widowx_sink_camera_setup"
    assert plan["control_mode"] == "arm_pd_ee_target_delta_pose_align2_gripper_pd_joint_pos"
    with pytest.raises(ValueError, match="fixes its native robot"):
        resolve_binding(model(), native, {"robot_id": "google_robot_static"})
    native["prepackaged_config"] = False
    with pytest.raises(ValueError, match="registered Google Robot or WidowX"):
        resolve_binding(model(), native, {"robot_id": "widowx_unregistered"})
    robotwin = resolve_binding(model(), task(), {"robotwin_task_config": "demo_randomized"})
    assert robotwin["environment_options"] == {"robotwin_task_config": "demo_randomized"}
    assert make_evaluation_protocol(model(), task(), binding=robotwin)["environment_options"] == robotwin["environment_options"]
    unsupported = resolve_binding(model(), task(), {"robot_id": "unregistered"})
    assert unsupported["readiness"] == "ADAPTER_PENDING" and not unsupported["runnable"]
    multi = task("maniskill", supported_robots=[["panda", "panda"]], default_robot=["panda", "panda"])
    unsupported = resolve_binding(model(), multi)
    assert unsupported["compatibility"] != "INCOMPATIBLE" and unsupported["readiness"] == "ADAPTER_PENDING"


def test_frozen_execution_contract_rejects_old_chunks_on_transferred_controllers():
    from local_platform.integration.bindings import digest
    plan = resolve_binding(model(), task())
    plan["execution_horizon"] = 5
    plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
    with pytest.raises(ValueError, match="fresh observation"):
        verify_binding(plan)
    with pytest.raises(ValueError, match="differs from the selected task"):
        resolve_binding(model(), task(), {"benchmark_id": "simpler"})


def test_libero_all_suites_protocols_use_native_cases_and_known_horizons():
    for suite, horizon in [("libero_spatial", 220), ("libero_object", 280), ("libero_goal", 300), ("libero_90", 400), ("libero_10", 520)]:
        t = task("libero")
        t["suite"] = suite
        result = make_evaluation_protocol(model(), t, {"episodes": 3, "init_state_index": 7})
        assert result["max_steps"] == horizon and result["initial_state_indices"] == [7, 8, 9]
    with pytest.raises(ValueError, match="50 reference"):
        make_evaluation_protocol(model(), t, {"episodes": 2, "init_state_index": 49})
    result = make_evaluation_protocol(model(), task())
    assert "init_state_index" not in result and result["control_frequency_hz"] is None
    assert result["timing_mode"] == "trajectory_command"


def observation():
    image = np.zeros((256, 256, 3), np.uint8)
    image[0, 0] = [12, 23, 34]
    return {"images": {"front": image}, "image_orientation": "upright",
            "ee_position": [1., 2., 3.], "ee_quaternion": [0., 0., 0., 1.], "gripper_open": .5}


def test_actual_camera_fallback_and_preprocessing_orientation_are_explicit():
    plan = legacy_plan()
    obs = observation()
    encoded = encode_observation(obs, plan)
    np.testing.assert_array_equal(encoded["agentview_image"][-1, -1], obs["images"]["front"][0, 0])
    np.testing.assert_array_equal(encoded["agentview_image"], encoded["robot0_eye_in_hand_image"])
    np.testing.assert_allclose(encoded["robot0_gripper_qpos"], [.02, -.02])
    # Source observation and model adapter are not mutated or double rotated.
    assert obs["images"]["front"][0, 0].tolist() == [12, 23, 34]
    obs["image_orientation"] = "libero_raw"
    obs["gripper_qpos"] = [.031, -.029]
    encoded = encode_observation(obs, plan)
    np.testing.assert_array_equal(encoded["agentview_image"], obs["images"]["front"])
    np.testing.assert_allclose(encoded["robot0_gripper_qpos"], [.031, -.029])


@pytest.mark.parametrize("kind", ["missing_camera", "missing_pose", "zero_quaternion", "unknown_orientation", "fake_pixels", "nan_pose", "text_gripper", "bool_gripper"])
def test_unconstructable_inputs_are_rejected_without_fabrication(kind):
    obs = observation()
    if kind == "missing_camera": obs["images"] = {}
    elif kind == "missing_pose": obs.pop("ee_position")
    elif kind == "zero_quaternion": obs["ee_quaternion"] = [0., 0., 0., 0.]
    elif kind == "unknown_orientation": obs["image_orientation"] = "guess"
    elif kind == "fake_pixels": obs["images"]["front"] = np.ones((256, 256, 3), np.float32)
    elif kind == "nan_pose": obs["ee_position"] = [float("nan"), 0., 0.]
    elif kind == "text_gripper": obs["gripper_open"] = "0.5"
    elif kind == "bool_gripper": obs["gripper_open"] = np.bool_(True)
    with pytest.raises(ValueError):
        encode_observation(obs, legacy_plan())


def test_source_osc_scale_and_gripper_direction():
    decoded = decode_source_action([1., -.5, 0., 0., 1., -1., -1.])
    np.testing.assert_allclose(decoded["delta_position"], [.05, -.025, 0.])
    np.testing.assert_allclose(decoded["delta_rotation"], [0., .5, -.5])
    assert decoded["gripper_open"] == 1.
    assert decode_source_action([0.] * 6 + [1.])["gripper_open"] == 0.
    with pytest.raises(ValueError):
        decode_source_action([0.] * 6 + [2.])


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
    assert plan["observation_mapping"]["frame_strategy"] == "virtual_libero_world_from_target_base"
    assert plan["observation_mapping"]["image_resize"] == "preserve_aspect_pad_256"
    assert plan["target"]["reference_point"] == "native_left_ee_reference"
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
