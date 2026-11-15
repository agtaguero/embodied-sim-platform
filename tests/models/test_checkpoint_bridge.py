"""Physical checkpoint-boundary checks without model/simulator imports."""
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.integration import checkpoint_mapping as bridge
from local_platform.vla.artifacts import file_sha256
from local_platform.vla.policy import VLAPolicy
from local_platform.integration.native_profile import OBSERVATIONS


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


def test_native_generic_path_preserves_each_checkpoint_tensor_exactly():
    raw, obs = native_observation()
    actual = bridge.prepare_observation(obs, plan())
    for key in OBSERVATIONS:
        assert actual[key].dtype == raw[key].dtype
        np.testing.assert_array_equal(actual[key], raw[key])
    # Native negative w and asymmetric measured fingers must not be canonicalized.
    assert actual["robot0_eef_quat"][3] < 0
    assert actual["robot0_gripper_qpos"][0] != -actual["robot0_gripper_qpos"][1]


@pytest.mark.native
def test_actual_frozen_libero_fixture_is_exact_when_installed():
    path = Path(__file__).resolve().parents[2] / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    if not path.is_file():
        pytest.skip("Optional native LIBERO fixture is not installed")
    assert file_sha256(path) == bridge.SOURCE_REFERENCE["fixture_sha256"]
    with np.load(path, allow_pickle=False) as stored:
        raw = {name: stored[name].copy() for name in OBSERVATIONS}
    obs = bridge.native_fixture_observation(raw, "put both the alphabet soup and the tomato sauce in the basket")
    restored = bridge.prepare_observation(obs, plan())
    for key in OBSERVATIONS:
        np.testing.assert_array_equal(restored[key], raw[key])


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
    policy.integration_plan = plan()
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


@pytest.mark.parametrize("benchmark,robot,arm", [
    ("maniskill", "panda", "right"), ("simpler", "widowx", "right"),
    ("robocasa", "PandaOmron", "right"), ("robotwin", "aloha-agilex", "left"),
    ("libero", "Panda", "left"), ("libero", "unknown", "right"),
])
def test_unregistered_checkpoint_targets_are_rejected(benchmark, robot, arm):
    with pytest.raises(ValueError, match="native LIBERO Panda/right"):
        plan(benchmark, robot, arm)


@pytest.mark.parametrize("damage", ["frame", "reference_point", "quaternion", "mapping", "benchmark", "camera"])
def test_inconsistent_native_semantics_fail_before_inference(damage):
    _, obs = native_observation()
    binding = plan()
    if damage == "frame": obs["state"]["arm"]["frame"] = "robot_base"
    if damage == "reference_point": obs["state"]["arm"]["reference_point"] = "unknown_tool"
    if damage == "quaternion": obs["state"]["arm"]["values"][3:] = [0, 0, 0, 0]
    if damage == "mapping": binding["observation_mapping"]["camera_fallback"] = "reuse_real_camera"
    if damage == "benchmark": obs["provenance"]["benchmark"] = "robotwin"
    if damage == "camera": obs["images"]["agentview"]["orientation"] = "upright"
    with pytest.raises(ValueError):
        bridge.prepare_observation(obs, binding)
