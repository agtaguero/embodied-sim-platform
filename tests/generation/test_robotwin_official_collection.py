"""Independent HDF5 row, language and timing checks for the two-stage contract."""
import hashlib
import json
import sys
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.data_assets.dataset import ROBOTWIN_PLAN, read_episode, validate_arrays, write_episode
from local_platform.data_assets.lerobot_schema import feature_mapping
from local_platform.generation.lerobot_export import training_instruction
from local_platform.generation.robotwin_shared.collection import FIELDS, TIMING, compare_reference


@pytest.fixture
def reference(tmp_path, monkeypatch):
    (tmp_path / "instruction").mkdir()
    language = {"seen": ["move the red cube", "move the crimson cube"], "unseen": ["move this block"]}
    (tmp_path / "instruction/episode_0000000.json").write_text(json.dumps({"seed": 12, **language}))
    (tmp_path / "data").mkdir()
    path = tmp_path / "data/episode_0000000.hdf5"
    arrays = {"sim_time_ns": np.array([0, 10, 10], dtype=np.int64), "rewards": np.zeros(2),
              "terminated": np.array([False, True]), "truncated": np.zeros(2, dtype=bool)}
    frames = np.arange(9, dtype=np.uint8).reshape(3, 1, 1, 3)
    arrays["obs__rgb_cam_head"] = frames.copy()
    monkeypatch.setitem(sys.modules, "data.decode_image_bit", SimpleNamespace(
        decode_image_bit=lambda value: np.frombuffer(value, dtype=np.uint8).reshape(1, 1, 3)))
    with h5py.File(path, "w") as output:
        output["additional_info/frequency"] = 15
        output["instructions"] = json.dumps(language["seen"])
        output["vision/cam_head/colors"] = np.asarray([x.tobytes() for x in frames[:-1]], dtype="S3")
        output["vision/cam_head/shape"] = frames.shape[1:]
        for n, field in enumerate(FIELDS):
            values = np.array([[n], [n + 5], [n + 8]], dtype=np.float32)
            output["state/" + field], output["action/" + field] = values[:-1], values[1:]
            arrays["obs__" + field], arrays["command__" + field] = values.copy(), values[1:].copy()
    return tmp_path, arrays, language


def test_official_time_and_instruction_contract(reference):
    directory, arrays, language = reference
    assert compare_reference(directory, arrays, language, 12, 15)["frames"] == 2
    profile = {"timing_mode": TIMING}
    validate_arrays(arrays, profile=profile)
    with pytest.raises(ValueError):
        validate_arrays(arrays)
    metadata = {"task_id": "cube", "profile": profile, "provenance": {"episode_instructions": language}}
    assert training_instruction(metadata) == language["seen"][0]
    assert training_instruction({**metadata, "profile": {}}) == "cube"


@pytest.mark.parametrize("mutation", ["action", "pixel", "instruction", "seed"])
def test_mismatch_fails_frame_comparison(reference, mutation):
    directory, arrays, language = reference
    if mutation == "action":
        arrays["command__left_arm_joint_states"][0] = arrays["obs__left_arm_joint_states"][0]
    elif mutation == "pixel":
        arrays["obs__rgb_cam_head"][1, 0, 0, 2] += 1
    elif mutation == "instruction":
        language["seen"].reverse()
    with pytest.raises(ValueError):
        compare_reference(directory, arrays, language, 13 if mutation == "seed" else 12, 15)


def test_published_plan_keeps_original_bytes_outside_training_rows(reference):
    directory, arrays, _ = reference
    path_bytes = b"independent native joint path fixture"
    arrays[ROBOTWIN_PLAN] = np.frombuffer(path_bytes, dtype=np.uint8)
    metadata = {"task_id": "fixture", "quality": {}, "profile": {"timing_mode": TIMING},
                "provenance": {"dual_arm_path_sha256": hashlib.sha256(path_bytes).hexdigest()}}
    stored = write_episode(directory, "original", arrays, metadata)
    _, restored = read_episode(directory, stored)
    assert restored[ROBOTWIN_PLAN].tobytes() == path_bytes
    assert all(field["key"] != ROBOTWIN_PLAN for field in feature_mapping(restored)[1].values())
    restored[ROBOTWIN_PLAN][0] ^= 1
    with pytest.raises(ValueError, match="replayed file"):
        write_episode(directory, "changed", restored, metadata)
