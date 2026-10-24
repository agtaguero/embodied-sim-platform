import copy
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.robotwin_augmentation import (
    compare_checkpoint, compare_initial, dense_commands, home_blend, scene_translation, source_reasons, source_segments,
)
from local_platform.generation.robotwin_augmentation_kinematics import Kinematics
from local_platform.generation.native_augmentation_robotwin import _apply_drive


def fixture():
    order = [f"entity0:{side}_joint{i}" for side in ("fl", "fr") for i in range(1, 9)] + [f"entity0:passive{i}" for i in range(22)]
    recipe = dict(task_id="stack_blocks_two", benchmark_id="robotwin", backend_id="sapien",
                  robot_id="aloha-agilex", control_mode="native_dense_joint_position_velocity")
    profile = {**recipe, "joint_order": order, "state_actor_order": ["0:box", "1:box", "2:table"],
               "physics_frequency_hz": 250., "command_fields": {key: {"joint_order": order, "chunk_shape": [15, 38]}
                   for key in ("joint_drive_position", "joint_drive_velocity", "feedforward_force")}}
    metadata = {"T": 10, "task_id": recipe["task_id"], "profile": profile, "quality": {"native_success": True},
                "provenance": {"provider": "robotwin_expert", "sampling_preset": "clean", "seed": 1,
                               "source": {"revision": "fixed-source"}}}
    arrays = {"obs__joint_position": np.zeros((11, 38), np.float32), "obs__joint_velocity": np.zeros((11, 38), np.float32),
              "state__actor_pose_wxyz": np.zeros((11, 3, 7), np.float32), "state__robot_base_pose_wxyz": np.zeros((11, 1, 7), np.float32),
              "command__valid_substeps": np.ones((10, 15), bool), "sim_time_ns": np.arange(11, dtype=np.int64) * 60_000_000}
    for key in ("joint_drive_position", "joint_drive_velocity", "feedforward_force"):
        arrays["command__" + key] = np.zeros((10, 15, 38), np.float32)
    return recipe, metadata, arrays


def test_source_requires_same_native_clean_schema_and_all_dense_fields():
    recipe, metadata, arrays = fixture()
    assert source_reasons(recipe, metadata, arrays) == []
    altered = copy.deepcopy(metadata)
    altered["provenance"]["provider"] = "robotwin_native_augmentation"
    assert any("递归" in reason for reason in source_reasons(recipe, altered, arrays))
    altered = copy.deepcopy(metadata)
    altered["provenance"]["sampling_preset"] = "randomized"
    assert source_reasons(recipe, altered, arrays)
    arrays.pop("command__feedforward_force")
    assert any("feedforward_force" in reason for reason in source_reasons(recipe, metadata, arrays))


@pytest.mark.parametrize("change", ["middle_partial", "hole", "empty", "integer_mask", "wrong_time"])
def test_dense_source_rejects_missing_or_invented_physics_substeps(change):
    recipe, metadata, arrays = fixture()
    if change == "middle_partial": arrays["command__valid_substeps"][3, -1] = False
    elif change == "hole": arrays["command__valid_substeps"][-1, 2] = False
    elif change == "empty": arrays["command__valid_substeps"][-1] = False
    elif change == "integer_mask": arrays["command__valid_substeps"] = arrays["command__valid_substeps"].astype(np.int8)
    elif change == "wrong_time": arrays["sim_time_ns"][-1] += 4_000_000
    assert source_reasons(recipe, metadata, arrays)


def test_dense_source_preserves_final_partial_and_explicit_window_substep_indices():
    recipe, metadata, arrays = fixture()
    arrays["command__valid_substeps"][-1, 3:] = False
    arrays["sim_time_ns"][-1] = 138 * 4_000_000
    arrays["command__joint_drive_position"] = np.arange(150 * 38, dtype=np.float32).reshape(10, 15, 38)
    assert source_reasons(recipe, metadata, arrays) == []
    dense, indices = dense_commands(arrays)
    assert len(indices) == 138
    assert indices[-1].tolist() == [9, 2]
    np.testing.assert_array_equal(dense["joint_drive_position"][-1], arrays["command__joint_drive_position"][9, 2])
    assert dense["feedforward_force"].shape == (138, 38)


def test_gripper_segments_follow_two_registered_object_arms_not_actor_names():
    _, metadata, arrays = fixture()
    dense, _ = dense_commands(arrays)
    order = metadata["profile"]["joint_order"]
    left, right = order.index("entity0:fl_joint7"), order.index("entity0:fr_joint7")
    dense["joint_drive_position"][:, [left, right]] = .045
    dense["joint_drive_position"][20:50, left] = -.01
    dense["joint_drive_position"][90:120, right] = -.01
    phase, grip, spans = source_segments(dense, order, [0, 1])
    assert spans == [(0, 20, "block1_approach"), (20, 50, "block1_gripper_closed"), (50, 90, "block2_approach"),
                     (90, 120, "block2_gripper_closed"), (120, 150, "release_and_retreat")]
    assert sorted(np.unique(phase)) == [0, 1, 2, 3, 4]
    np.testing.assert_allclose(grip[20], [0, 1])
    with pytest.raises(ValueError, match="unambiguous"):
        source_segments(dense, order, [1, 0])


def test_seeded_reconstruction_rejects_state_drift_before_binding_semantic_objects():
    _, metadata, arrays = fixture()
    initial = {key: value[0].copy() for key, value in arrays.items() if key.startswith(("obs__", "state__"))}
    assert max(compare_initial(metadata["profile"], arrays, initial).values()) == 0
    initial["state__actor_pose_wxyz"][0, 0] += .001
    with pytest.raises(ValueError, match="initial state differs"):
        compare_initial(metadata["profile"], arrays, initial)


def test_translation_is_bounded_seeded_and_home_reference_is_continuous():
    delta = scene_translation(5)
    np.testing.assert_array_equal(delta, scene_translation(5))
    assert not np.array_equal(delta, scene_translation(6))
    assert .005 <= np.linalg.norm(delta) < .018 and delta[2] == 0
    assert home_blend([0, 0, 0], [0, 0, 0]) == 0
    assert home_blend([.15, 0, 0], [0, 0, 0]) == 1
    assert home_blend([.075, 0, 0], [0, 0, 0]) == pytest.approx(.5)


@pytest.mark.parametrize("frequency", [None, 0, 240, float("nan")])
def test_source_rejects_missing_or_changed_physics_rate(frequency):
    recipe, metadata, arrays = fixture()
    metadata["profile"]["physics_frequency_hz"] = frequency
    assert source_reasons(recipe, metadata, arrays)


def test_live_checkpoint_checks_hidden_state_separately_from_old_source_observations():
    before = {"object_velocity": np.zeros((2, 6)), "joint_drive_velocity": np.zeros(38)}
    after = copy.deepcopy(before)
    assert max(compare_checkpoint(before, after).values()) == 0
    after["object_velocity"][0, 0] = .001
    with pytest.raises(ValueError, match="checkpoint restoration"):
        compare_checkpoint(before, after)


def test_audit_rejects_inherited_expert_completion_metadata(monkeypatch):
    from scripts.validation import validate_robotwin_augmentation as audit
    original = {"sha256": "source-sha"}
    metadata = {"task_id": "stack_blocks_two", "profile": {"end_condition": "native expert returns"},
                "provenance": {"source_episode_sha256": "source-sha", "augmentation_adapter": audit.ADAPTER,
                               "task_expert_executed": False}}
    monkeypatch.setattr(audit, "read_manifest", lambda directory: {"status": "READY", "native_success_verified": True})
    monkeypatch.setattr(audit, "iter_episodes", lambda directory: [(original if directory == "source" else metadata, {})])
    with pytest.raises(ValueError, match="completion metadata"):
        audit.check_dataset("output", "source")


def test_apply_drive_sets_every_joint_and_force_without_substituting_measured_qpos():
    values = []
    joints = [SimpleNamespace(set_drive_target=lambda value, i=i: values.append(("p", i, value)),
                              set_drive_velocity_target=lambda value, i=i: values.append(("v", i, value))) for i in range(3)]
    entity = SimpleNamespace(get_active_joints=lambda: joints, set_qf=lambda value: values.append(("f", value.copy())))
    _apply_drive([entity], {"joint_drive_position": np.array([1, 2, 3]), "joint_drive_velocity": np.array([4, 5, 6]),
                            "feedforward_force": np.array([7, 8, 9])})
    assert values[:6] == [("p", 0, 1), ("v", 0, 4), ("p", 1, 2), ("v", 1, 5), ("p", 2, 3), ("v", 2, 6)]
    np.testing.assert_array_equal(values[-1][1], [7, 8, 9])


@pytest.mark.parametrize("bad", ["none", "inactive", "error_vector", "nan"])
def test_ik_handles_cpp_error_vector_and_enforces_frozen_joints(bad):
    class Pose:
        p = np.zeros(3)
        def inv(self): return self
        def __mul__(self, other): return self
    kin = object.__new__(Kinematics)
    pose = Pose()
    kin.base = pose
    kin.arms = [{"side": "left", "link": 0, "tool": pose, "indices": [0, 1], "mask": np.array([1, 1, 0, 0])}]
    result = np.array([.01, .02, 0., 0.])
    error = np.zeros(6)
    if bad == "inactive": result[2] = .01
    elif bad == "error_vector": error[1] = .1
    elif bad == "nan": error[1] = np.nan
    kin.model = SimpleNamespace(compute_inverse_kinematics=lambda *args, **kwargs: (result, True, error))
    kin.forward = lambda result: [pose]
    if bad == "none":
        output, norm = kin.inverse(np.zeros(4), [pose], [1.])
        np.testing.assert_array_equal(output, result)
        assert norm == 0
    else:
        with pytest.raises(ValueError): kin.inverse(np.zeros(4), [pose], [1.])
