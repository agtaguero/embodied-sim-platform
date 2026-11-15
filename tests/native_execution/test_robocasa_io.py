import numpy as np
import pytest

from local_platform.robocasa_execution import io


def observed():
    result = {name: np.arange(size, dtype=np.float32) + index * 10
              for index, (name, size) in enumerate(io.STATE_FIELDS)}
    result.update({name: np.broadcast_to(np.arange(256, dtype=np.uint8)[:, None, None],
                                        (256, 256, 3)).copy() for name in io.CAMERAS})
    result[io.INSTRUCTION] = "Close the blender lid."
    return result


def test_state_order_no_clip_and_no_second_image_flip():
    raw = observed()
    result = io.observation(raw)
    assert result["state"].shape == (16,) and result["state"].dtype == np.float32
    assert result["state"].tolist() == [0, 1, 2, 10, 11, 12, 13, 20, 21, 22, 30, 31, 32, 33, 40, 41]
    for name in io.CAMERAS:
        np.testing.assert_array_equal(result["images"][name], raw[name])
        assert not np.shares_memory(result["images"][name], raw[name])
    assert io.summary(result)["quaternion_order"] == "xyzw"
    model = io.model_input(result)
    assert model["images"][io.CAMERAS[0]].shape == (256, 256, 3)
    assert model["prompt"] == raw[io.INSTRUCTION]


@pytest.mark.parametrize("bad", [np.zeros(7), np.zeros(11), np.zeros(13), [True] * 12,
                                 ["0"] * 12, np.full(12, np.nan), np.full(12, np.inf),
                                 np.zeros((1, 12))])
def test_invalid_actions_are_rejected(bad):
    with pytest.raises(ValueError):
        io.action(bad)


def test_all_action_fields_preserved_without_clipping_or_binary_conversion():
    raw = np.arange(12, dtype=np.float64) - 3
    mapped = io.gym_action(raw)
    assert mapped["action.base_motion"].tolist() == [4, 5, 6, 7]
    assert mapped["action.gripper_close"].tolist() == [3]
    assert mapped["action.control_mode"].tolist() == [8]
    np.testing.assert_array_equal(np.concatenate(list(mapped.values())), raw)
    assert all(value.dtype == np.float64 for value in mapped.values())
    assert io.action_chunk(np.tile(raw, (50, 1))).shape == (50, 12)
    for bad in (np.zeros((0, 12)), np.zeros((51, 12)), np.zeros((3, 7))):
        with pytest.raises(ValueError):
            io.action_chunk(bad)


def test_native_thresholds_and_float64_range_are_not_changed():
    raw = np.zeros(12, dtype=np.float64)
    raw[6] = raw[11] = np.nextafter(0.5, 0.0)
    raw[0] = 1e40  # Native controllers own saturation, not a float32 range check.
    mapped = io.gym_action(raw)
    assert mapped["action.gripper_close"][0] < 0.5
    assert mapped["action.control_mode"][0] < 0.5
    assert mapped["action.end_effector_position"][0] == 1e40
    np.testing.assert_array_equal(np.concatenate(list(mapped.values())), raw)


@pytest.mark.parametrize("mutation", ["missing_camera", "float_camera", "small_camera", "missing_state",
                                      "bad_state", "bad_instruction"])
def test_missing_or_invalid_observation_never_synthesized(mutation):
    raw = observed()
    if mutation == "missing_camera":
        del raw[io.CAMERAS[0]]
    elif mutation == "float_camera":
        raw[io.CAMERAS[0]] = raw[io.CAMERAS[0]].astype(float)
    elif mutation == "small_camera":
        raw[io.CAMERAS[0]] = raw[io.CAMERAS[0]][:128]
    elif mutation == "missing_state":
        del raw[io.STATE_ORDER[0]]
    elif mutation == "bad_state":
        raw[io.STATE_ORDER[0]][0] = np.nan
    else:
        raw[io.INSTRUCTION] = " "
    with pytest.raises(ValueError):
        io.observation(raw)
