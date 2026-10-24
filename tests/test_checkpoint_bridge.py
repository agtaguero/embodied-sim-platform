"""Physical checkpoint-boundary checks without model/simulator imports."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.integration.processors import quaternion_to_matrix, rotvec_to_quaternion
from local_platform.vla import checkpoint_bridge as bridge
from local_platform.vla.artifacts import file_sha256
from local_platform.vla.policy import VLAPolicy
from local_platform.vla.profile import OBSERVATIONS


def plan(benchmark="libero", robot="Panda", arm="right"):
    return {"checkpoint_profile": bridge.CHECKPOINT_PROFILE, "benchmark_id": benchmark,
            "robot_id": robot, "controlled_arm": arm,
            "observation_mapping": bridge.mapping_for_benchmark(benchmark, robot, arm),
            "action_mapping": bridge.action_mapping()}


def native_observation():
    raw = {name: np.zeros(shape, dtype=dtype) for name, (dtype, shape) in OBSERVATIONS.items()}
    raw["agentview_image"][3, 4] = [11, 22, 33]
    raw["robot0_eye_in_hand_image"][7, 8] = [44, 55, 66]
    raw["robot0_eef_pos"][:] = [-.046, -.0035, .702]
    raw["robot0_eef_quat"][:] = bridge.SOURCE_REFERENCE["quaternion_reference_xyzw"]
    raw["robot0_gripper_qpos"][:] = [.03872, -.03871]
    return raw, bridge.native_fixture_observation(raw, "put the book in the caddy")


def transferred(benchmark="maniskill", robot="panda", arm="right"):
    _, obs = native_observation()
    binding = plan(benchmark, robot, arm)
    obs["provenance"] = {"benchmark": benchmark, "robot": robot, "controlled_arm": arm}
    obs["state"].pop("gripper_joints")
    obs["state"]["arm"].update(frame=binding["observation_mapping"]["target_frame"],
                               reference_point=binding["observation_mapping"]["target_reference_point"])
    obs["state"]["arm"]["values"][:3] = [.63, .01, .18]
    obs["frames"]["world_from_robot_base"] = np.eye(4).tolist()
    for camera in obs["images"].values():
        camera["orientation"] = "upright"
    return obs, binding


def test_native_generic_path_preserves_each_checkpoint_tensor_exactly():
    raw, obs = native_observation()
    actual = bridge.prepare_observation(obs, plan())
    for key in OBSERVATIONS:
        assert actual[key].dtype == raw[key].dtype
        np.testing.assert_array_equal(actual[key], raw[key])
    # Native negative w and asymmetric measured fingers must not be canonicalized.
    assert actual["robot0_eef_quat"][3] < 0
    assert actual["robot0_gripper_qpos"][0] != -actual["robot0_gripper_qpos"][1]


def test_actual_frozen_libero_fixture_is_exact_when_installed():
    path = Path(__file__).resolve().parents[1] / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    if not path.is_file():
        pytest.skip("Optional native LIBERO fixture is not installed")
    assert file_sha256(path) == bridge.SOURCE_REFERENCE["fixture_sha256"]
    with np.load(path, allow_pickle=False) as stored:
        raw = {name: stored[name].copy() for name in OBSERVATIONS}
    obs = bridge.native_fixture_observation(raw, "put both the alphabet soup and the tomato sauce in the basket")
    restored = bridge.prepare_observation(obs, plan())
    for key in OBSERVATIONS:
        np.testing.assert_array_equal(restored[key], raw[key])


def test_base_pose_is_mapped_into_measured_source_reference_and_q_sign_is_aligned():
    obs, binding = transferred()
    original = copy.deepcopy(obs)
    one = bridge.prepare_observation(obs, binding)
    np.testing.assert_allclose(one["robot0_eef_pos"], [.12, .01, .60], atol=1e-7)
    obs["state"]["arm"]["values"][3:] = (-np.asarray(obs["state"]["arm"]["values"][3:])).tolist()
    two = bridge.prepare_observation(obs, binding)
    np.testing.assert_array_equal(one["robot0_eef_quat"], two["robot0_eef_quat"])
    np.testing.assert_array_equal(one["robot0_eef_quat"], original["state"]["arm"]["values"][3:])
    assert one["robot0_eef_quat"][3] < 0  # Reference hemisphere, not w >= 0.
    assert binding["observation_mapping"]["reference_point_strategy"] == "experimental_identity_tcp"
    assert "not_physical_calibration" in binding["observation_mapping"]["calibration"]


def test_world_pose_and_output_deltas_use_inverse_measured_base_rotations():
    obs, binding = transferred("robotwin", "aloha-agilex", "left")
    world_from_base = np.eye(4)
    world_from_base[:3, :3] = quaternion_to_matrix(rotvec_to_quaternion([0, 0, np.pi / 2]))
    world_from_base[:3, 3] = [3., 4., .2]
    base_position = np.array([.63, .01, .18])
    base_quat = np.array(bridge.SOURCE_REFERENCE["quaternion_reference_xyzw"])
    rotation = rotvec_to_quaternion([0, 0, np.pi / 2])
    # Independent xyzw product for world orientation.
    world_quat = np.r_[rotation[3] * base_quat[:3] + base_quat[3] * rotation[:3]
                      + np.cross(rotation[:3], base_quat[:3]),
                      rotation[3] * base_quat[3] - np.dot(rotation[:3], base_quat[:3])]
    obs["frames"]["world_from_robot_base"] = world_from_base.tolist()
    obs["state"]["arm"]["values"] = np.r_[world_from_base[:3, :3] @ base_position
                                             + world_from_base[:3, 3], world_quat].tolist()
    prepared = bridge.prepare_observation(obs, binding)
    np.testing.assert_allclose(prepared["robot0_eef_pos"], [.12, .01, .6], atol=1e-7)
    np.testing.assert_allclose(quaternion_to_matrix(prepared["robot0_eef_quat"]),
                               quaternion_to_matrix(base_quat), atol=1e-7)
    source = np.array([[1, 0, 0, 1, 0, 0, 0]], np.float32)
    decoded = bridge.decode_actions(source, obs, binding)[0]
    np.testing.assert_allclose(decoded["groups"][0]["values"], [0, .05, 0, 0, .5, 0], atol=1e-7)
    assert decoded["groups"][0]["frame"] == "world"
    assert decoded["groups"][0]["reference_point"] == "native_left_ee_reference"


def test_transferred_images_keep_aspect_ratio_and_use_real_wrist_when_present():
    obs, binding = transferred()
    obs["images"]["agentview"]["data"] = np.full((120, 200, 3), [10, 20, 30], np.uint8)
    obs["images"]["eye_in_hand"]["data"] = np.full((120, 200, 3), [40, 50, 60], np.uint8)
    result = bridge.prepare_observation(obs, binding)
    front, wrist = result["agentview_image"][::-1, ::-1], result["robot0_eye_in_hand_image"][::-1, ::-1]
    np.testing.assert_array_equal(front[51:204], np.full((153, 256, 3), [10, 20, 30], np.uint8))
    assert not front[:51].any() and not front[204:].any()
    np.testing.assert_array_equal(wrist[100, 100], [40, 50, 60])
    obs["images"].pop("eye_in_hand")
    result = bridge.prepare_observation(obs, binding)
    np.testing.assert_array_equal(result["agentview_image"], result["robot0_eye_in_hand_image"])


@pytest.mark.parametrize("direction", [-1., -.2, 0., .2, 1.])
def test_gripper_commands_are_directions_with_zero_hold_not_opening_targets(direction):
    _, obs = native_observation()
    source = np.array([[.2, -.4, .6, .02, -.04, .06, direction]], np.float32)
    action = bridge.decode_actions(source, obs, plan())[0]
    np.testing.assert_allclose(action["groups"][0]["values"], [.01, -.02, .03, .01, -.02, .03], atol=1e-8)
    assert action["groups"][1] == {"name": "gripper", "kind": "gripper_direction",
        "values": [float(np.sign(direction))], "units": "direction", "positive": "close"}
    assert action["sample_period_s"] == .05
    np.testing.assert_array_equal(action["source"]["values"], source[0])


@pytest.mark.parametrize("damage", ["frame", "reference_point", "base_transform", "quaternion", "mapping", "benchmark", "camera"])
def test_undeclared_or_inconsistent_transfer_semantics_fail_before_inference(damage):
    obs, binding = transferred()
    if damage == "frame": obs["state"]["arm"]["frame"] = "world"
    if damage == "reference_point": obs["state"]["arm"]["reference_point"] = "unknown_tool"
    if damage == "base_transform": obs["frames"] = {}
    if damage == "quaternion": obs["state"]["arm"]["values"][3:] = [0, 0, 0, 0]
    if damage == "mapping": binding["observation_mapping"]["source_world_from_robot_base"][0][3] = 0
    if damage == "benchmark": obs["provenance"]["benchmark"] = "libero"
    if damage == "camera": obs["images"]["agentview"]["orientation"] = "libero_raw"
    with pytest.raises(ValueError):
        bridge.prepare_observation(obs, binding)


def test_native_requires_both_original_cameras_and_ordered_finger_joints():
    _, obs = native_observation()
    obs["images"].pop("eye_in_hand")
    with pytest.raises(ValueError, match="wrist"):
        bridge.prepare_observation(obs, plan())
    _, obs = native_observation()
    obs["state"]["gripper_joints"]["joint_names"].reverse()
    with pytest.raises(ValueError, match="ordered"):
        bridge.prepare_observation(obs, plan())


def test_bound_policy_uses_generic_bridge_and_legacy_policy_retains_native_arrays():
    raw, obs = native_observation()
    calls = []
    def predict(observation, instruction):
        calls.append((observation, instruction))
        return np.array([[.1, .2, .3, 0, 0, 0, .2]], np.float32)
    policy = VLAPolicy.__new__(VLAPolicy)
    policy.native = SimpleNamespace(predict_chunk=predict)
    policy.prediction_horizon = 1
    policy.integration_plan = plan()
    actions = policy.predict_chunk(obs, obs["instruction"])
    assert isinstance(actions, list) and actions[0]["groups"][1]["values"] == [1.]
    for key in raw:
        np.testing.assert_array_equal(calls[0][0][key], raw[key])
    with pytest.raises(ValueError, match="Instruction differs"):
        policy.predict_chunk(obs, "different instruction")
    assert len(calls) == 1
    policy.integration_plan = None
    chunk = policy.predict_chunk(raw, obs["instruction"])
    assert isinstance(chunk, np.ndarray) and chunk.shape == (1, 7)


def test_validation_report_checks_complete_generic_fixture_with_only_one_forward(tmp_path, monkeypatch):
    raw, _ = native_observation()
    directory = tmp_path / ".local-data/vla-fixtures"
    directory.mkdir(parents=True)
    fixture = directory / "libero10-task0-init0.npz"
    np.savez(fixture, **raw)
    fixture.with_suffix(".json").write_text(json.dumps({"instruction": "put the book in the caddy", "sha256": file_sha256(fixture)}))
    monkeypatch.setattr("local_platform.vla.policy.ROOT", tmp_path)
    policy = VLAPolicy.__new__(VLAPolicy)
    policy.manifest = {"fixture_metadata_sha256": file_sha256(fixture.with_suffix(".json")),
                       "observation_fixture_sha256": file_sha256(fixture)}
    policy.manifest_sha256, policy.weights_sha256 = "a" * 64, "b" * 64
    policy.prediction_horizon = policy.execution_horizon = 2
    # A transfer-bound policy must still validate the native checkpoint fixture.
    policy.integration_plan = plan("maniskill", "panda", "right")
    calls, resets = [], []
    def predict(observation, instruction):
        calls.append(instruction)
        return np.zeros((2, 7), np.float32)
    policy.native = SimpleNamespace(predict_chunk=predict, reset=resets.append, metadata={"test_only": True})
    report = policy.validation_report()
    assert calls == ["put the book in the caddy"] and resets == [42]
    validation = report["generic_bridge_validation"]
    assert validation["native_observation_exact"] and validation["actual_forward_count"] == 1
    assert validation["decoded_action_count"] == 2


def test_pending_catalog_targets_can_describe_missing_controller_without_imports():
    for benchmark, robot in [("unknown", None), ("maniskill", ["panda", "panda"]), ("simpler", "unknown")]:
        assert bridge.mapping_for_benchmark(benchmark, robot, "right")["target_reference_point"] == "unsupported_controller"
