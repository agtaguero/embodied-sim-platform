"""Physical IO and lossless wire tests without checkpoint/simulator dependencies."""
import copy

import numpy as np
import pytest

from local_platform.integration.schema import validate_observation, validate_action
from local_platform.integration.wire import (observation_to_tensors, observation_from_tensors,
                                              action_to_tensor, action_from_tensor)


def observation():
    return {"schema_version": "robot-observation.v1", "instruction": "pick up the object",
            "images": {"head": {"data": np.arange(90, dtype=np.uint8).reshape(5, 6, 3),
                                "role": "front", "orientation": "upright"}},
            "state": {"arm": {"kind": "ee_pose", "values": [.2, .3, .4, 0, 0, 0, 1],
                              "frame": "robot_base", "reference_point": "tcp", "units": "m,xyzw"},
                      "gripper": {"kind": "gripper_opening", "values": [.25], "units": "fraction"}},
            "frames": {"world_from_robot_base": [[0, -1, 0, 2], [1, 0, 0, 3], [0, 0, 1, 4], [0, 0, 0, 1]]},
            "provenance": {"benchmark": "synthetic", "robot": "test", "controlled_arm": "right"}}


def test_camera_resolution_and_physical_metadata_survive_roundtrip_exactly():
    original = observation()
    tensors = observation_to_tensors(original)
    decoded = observation_from_tensors(tensors)
    np.testing.assert_array_equal(decoded["images"]["head"]["data"], original["images"]["head"]["data"])
    for key in ("state", "frames", "provenance", "instruction"):
        assert decoded[key] == original[key]
    assert "data" in original["images"]["head"] and "tensor" not in original["images"]["head"]


@pytest.mark.parametrize("kind,units,values", [("joint_position", "rad", [.2, -.3]),
                                              ("joint_velocity", "rad/s", [1., 2., 3.]),
                                              ("joint_effort", "Nm", [9.])])
def test_wire_does_not_assume_seven_dimensional_osc_action(kind, units, values):
    action = {"schema_version": "robot-action.v1", "sample_period_s": .02,
              "groups": [{"name": "left_arm", "kind": kind, "values": values,
                          "units": units, "joint_names": [f"joint{i}" for i in range(len(values))]}]}
    assert action_from_tensor(action_to_tensor(action)) == action


@pytest.mark.parametrize("fault", ["units", "frame", "nonrigid", "quaternion", "pixels", "duplicate_role"])
def test_invalid_observation_semantics_fail_closed(fault):
    value = observation()
    if fault == "units": value["state"]["arm"]["units"] = "mm,wxyz"
    elif fault == "frame": value["state"]["arm"]["frame"] = "missing"
    elif fault == "nonrigid": value["frames"]["world_from_robot_base"][0][1] = -2
    elif fault == "quaternion": value["state"]["arm"]["values"][-1] = 0
    elif fault == "pixels": value["images"]["head"]["data"] = np.ones((3, 3, 3))
    else: value["images"]["another"] = copy.deepcopy(value["images"]["head"])
    with pytest.raises(ValueError): validate_observation(value)


def test_wire_rejects_duplicate_unreferenced_and_truncated_pixels():
    tensors = observation_to_tensors(observation())
    with pytest.raises(ValueError, match="duplicate"):
        observation_from_tensors([*tensors, tensors[1]])
    tensors[1].data = tensors[1].data[:-1]
    with pytest.raises(ValueError, match="byte count"):
        observation_from_tensors(tensors)


@pytest.mark.parametrize("value", [-.5, .5, 2, float("nan"), True, "1"])
def test_gripper_direction_cannot_be_misread_as_fraction(value):
    action = {"schema_version": "robot-action.v1", "sample_period_s": .05,
              "groups": [{"name": "gripper", "kind": "gripper_direction", "values": [value],
                          "units": "direction", "positive": "close"}]}
    with pytest.raises(ValueError): validate_action(action)
