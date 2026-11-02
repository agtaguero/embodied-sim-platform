import numpy as np
import pytest

from local_platform.robotwin_execution import io


def native():
    return {"joint_action": {"left_arm": np.arange(6), "right_arm": np.arange(6) + 10,
                             "left_gripper": .25, "right_gripper": .75},
            "observation": {name: {"rgb": np.full((4, 5, 3), i, dtype=np.uint8)}
                            for i, name in enumerate(io.CAMERAS)}}


def test_three_real_cameras_and_both_arms_keep_native_order_without_aliasing():
    source = native()
    value = io.observation(source, "pick the left bottle")
    assert value["state"].tolist() == [0, 1, 2, 3, 4, 5, .25, 10, 11, 12, 13, 14, 15, .75]
    for i, name in enumerate(io.CAMERAS.values()):
        assert (value["images"][name] == i).all()
    source["observation"]["head_camera"]["rgb"][:] = 99
    assert not value["images"]["cam_high"].any()
    encoded = io.model_input(value)
    assert encoded["images"]["cam_high"].shape == (3, 4, 5)
    assert encoded["prompt"] == "pick the left bottle"
    assert io.summary(value)["state_semantics"] == "native_joint_drive_targets_and_native_gripper_values"


@pytest.mark.parametrize("camera", list(io.CAMERAS))
def test_missing_camera_cannot_reuse_other_camera(camera):
    source = native()
    del source["observation"][camera]
    with pytest.raises(KeyError):
        io.observation(source, "task")


@pytest.mark.parametrize("field", ["left_arm", "right_arm", "left_gripper", "right_gripper"])
def test_missing_arm_or_gripper_cannot_hold_or_substitute(field):
    source = native()
    del source["joint_action"][field]
    with pytest.raises(KeyError):
        io.observation(source, "task")


@pytest.mark.parametrize("value", [np.zeros(7), np.zeros(16), np.zeros((1, 14)),
                                  [True] * 14, ["1"] * 14, [float("nan")] * 14,
                                  [float("inf")] * 14, [1e100] * 14])
def test_no_single_arm_wrong_dimension_or_nonfinite_action(value):
    with pytest.raises(ValueError):
        io.action(value)


def test_chunk_preserves_bilateral_targets_and_native_gripper_saturation_boundary():
    values = np.arange(28, dtype=np.float64).reshape(2, 14)
    assert np.array_equal(io.action_chunk(values, max_actions=2), values.astype(np.float32))
    for invalid in [[], values[0], np.zeros((2, 7)), np.zeros((3, 14))]:
        with pytest.raises(ValueError):
            io.action_chunk(invalid, max_actions=2)


@pytest.mark.parametrize("pixels", [np.zeros((4, 5, 3)), np.zeros((4, 5, 4), dtype=np.uint8),
                                   np.zeros((0, 5, 3), dtype=np.uint8)])
def test_no_image_coercion_or_empty_rgb(pixels):
    source = native()
    source["observation"]["left_camera"]["rgb"] = pixels
    with pytest.raises(ValueError):
        io.observation(source, "task")
