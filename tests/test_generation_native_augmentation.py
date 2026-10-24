"""CPU checks for source semantics, reference transforms and state restoration."""
import copy
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.native_augmentation import (
    offsets, restore_state, retarget_positions, segments, source_reasons, state_tree, source_family,
    validate_source_manifest,
)


def source_fixture(task="PickCube-v1"):
    joints = [f"panda_joint{i}" for i in range(1, 8)] + ["panda_finger_joint1", "panda_finger_joint2"]
    recipe = dict(task_id=task, provider="maniskill_native_augmentation", benchmark_id="maniskill",
                  backend_id="sapien", robot_id="panda", control_mode="pd_joint_pos")
    metadata = dict(T=30, task_id=task, quality={"native_success": True},
                    provenance={"provider": "maniskill_motionplanning", "runtime_version": "3.0.1", "seed": 2},
                    profile={**{key: recipe[key] for key in ("benchmark_id", "backend_id", "robot_id", "control_mode")},
                             "observation_fields": {"qpos": {"joint_order": joints}},
                             "command_fields": {"environment_action": {"joint_order": joints[:7] + ["gripper_mimic_normalized"],
                                                                        "mode": "absolute_joint_position"}}})
    command = np.zeros((30, 8), np.float32)
    command[:, -1] = -1
    if task == "PickCube-v1":
        command[:10, -1] = 1
    command[16:, 0] = np.arange(14) + 1
    cube = np.zeros((31, 13), np.float32)
    cube[20:, 0] = .01
    arrays = {"command__environment_action": command, "obs__qpos": np.zeros((31, 9)),
              "state__articulations_panda": np.zeros((31, 31)), "state__actors_cube": cube,
              "state__actors_" + ("goal_site" if task == "PickCube-v1" else "goal_region"): np.zeros((31, 13))}
    return recipe, metadata, arrays


def test_source_admission_requires_explicit_native_joint_semantics():
    recipe, metadata, arrays = source_fixture()
    assert source_reasons(recipe, metadata, arrays) == []
    changed = copy.deepcopy(metadata)
    changed["profile"]["observation_fields"]["qpos"]["joint_order"].reverse()
    assert any("关节顺序" in reason for reason in source_reasons(recipe, changed, arrays))
    changed = copy.deepcopy(metadata)
    changed["provenance"]["provider"] = "unknown_capture"
    assert any("语义" in reason for reason in source_reasons(recipe, changed, arrays))
    changed = copy.deepcopy(metadata)
    changed["provenance"]["runtime_version"] = "4.0"
    assert source_reasons(recipe, changed, arrays)
    arrays["command__environment_action"][15, -1] = .2
    assert any("夹爪" in reason for reason in source_reasons(recipe, metadata, arrays))


@pytest.mark.parametrize("verified", [False, None, "true", 1])
def test_imported_self_declared_success_cannot_bypass_native_source_gate(verified):
    with pytest.raises(ValueError, match="自声明"):
        validate_source_manifest({"native_success_verified": verified})
    validate_source_manifest({"native_success_verified": True})


def test_source_rejects_partial_and_incompatible_state():
    recipe, metadata, arrays = source_fixture()
    arrays["state__actors_cube"] = np.zeros((31, 7))
    assert any("state__actors_cube" in reason for reason in source_reasons(recipe, metadata, arrays))
    metadata["quality"]["native_success"] = False
    assert any("成功" in reason for reason in source_reasons(recipe, metadata, arrays))


def test_state_tree_uses_explicit_native_paths_and_rejects_ambiguous_flattening():
    tree, mapping = state_tree({"actors": {"goal_site": np.zeros((1, 3))}},
                               {"state__actors_goal_site": np.asarray([[1., 2., 3.]])})
    assert mapping == {"state__actors_goal_site": ["actors", "goal_site"]}
    np.testing.assert_array_equal(tree["actors"]["goal_site"], [[1, 2, 3]])
    with pytest.raises(ValueError, match="Ambiguous"):
        state_tree({"a_b": {"c": np.zeros((1, 1))}, "a": {"b_c": np.zeros((1, 1))}},
                   {"state__a_b_c": np.zeros((1, 1))})
    with pytest.raises(ValueError, match="lacks"):
        state_tree({"actors": {"cube": np.zeros((1, 13))}}, {})


def test_restore_resets_controller_and_explicitly_restores_hidden_target():
    events = []
    state = {"actors": {"cube": np.zeros((1, 3))}, "controller": {"target": np.zeros((1, 2))}}
    native = SimpleNamespace(get_state_dict=lambda: state)
    def set_physics(value):
        events.append("physics")
        state["actors"] = value["actors"]
    def set_controller(value):
        events.append("controller")
        state["controller"] = value
    native.set_state_dict = set_physics
    native.agent = SimpleNamespace(controller=SimpleNamespace(reset=lambda: events.append("reset")),
                                   set_controller_state=set_controller)
    result = restore_state(native, {"state__actors_cube": np.asarray([[1., 2., 3.]]),
                                    "state__controller_target": np.asarray([[4., 5.]])})
    assert events == ["physics", "reset", "controller"]
    assert result["max_abs_error"] == 0
    native.set_state_dict = lambda value: None
    with pytest.raises(ValueError, match="restoration differs"):
        restore_state(native, {"state__actors_cube": np.asarray([[9., 2., 3.]]),
                               "state__controller_target": np.asarray([[4., 5.]])})


def test_pick_segments_are_derived_from_source_gripper_and_arm_motion():
    _, _, arrays = source_fixture()
    phase, spans = segments("PickCube-v1", arrays)
    assert spans == [(0, 10, "object_approach"), (10, 16, "object_grasp"), (16, 30, "goal_transport")]
    assert phase.tolist() == [0] * 10 + [1] * 6 + [2] * 14
    pose = np.tile([0., 0., 1., 1., 0., 0., 0.], (30, 1))
    targets = retarget_positions(pose, phase, spans, np.array([.02, 0, 0]), np.array([.01, .01, 0]))
    np.testing.assert_array_equal(targets[0], pose[0])
    np.testing.assert_allclose(targets[10:16, :3], np.tile([.02, 0, 1], (6, 1)))
    np.testing.assert_allclose(targets[-1, :3], [.01, .01, 1])
    np.testing.assert_array_equal(targets[:, 3:], pose[:, 3:])
    assert np.max(np.linalg.norm(np.diff(targets[:, :3], axis=0), axis=1)) < .006


def test_push_contact_uses_measured_object_displacement_and_seeded_offsets():
    _, _, arrays = source_fixture("PushCube-v1")
    phase, spans = segments("PushCube-v1", arrays)
    assert spans[1][0] == 19
    obj, goal = offsets(1, "PushCube-v1")
    np.testing.assert_array_equal(obj, goal)
    np.testing.assert_array_equal(obj, offsets(1, "PushCube-v1")[0])
    assert not np.array_equal(obj, offsets(2, "PushCube-v1")[0])
    assert .005 <= np.linalg.norm(obj) <= .036


def test_provider_identity_includes_augmentation_state_and_execution_modules():
    from local_platform.generation import native_augmentation
    registry = Path(native_augmentation.__file__).parent / "providers/maniskill_native_augmentation.json"
    provider = json.loads(registry.read_text())
    assert provider["module"] == "native_augmentation_maniskill"
    assert {"local_platform/generation/native_augmentation.py", "local_platform/generation/native_maniskill.py",
            "local_platform/generation/native.py"} <= set(provider["sources"])


@pytest.mark.parametrize("field", ["source_dataset_id", "source_dataset_sha256", "source_episode_sha256", "source_candidate_id", "source_family_id", "source_split"])
def test_publication_rejects_every_changed_source_identity(field):
    entry = dict(sha256="episode-sha", candidate_id="original", source_family_id="family", split="TRAIN")
    plan = {"source": {"dataset_id": "dataset", "manifest": {"sha256": "dataset-sha", "episodes": [entry]}},
            "request": {"split": "TRAIN"}}
    metadata = {"source_family_id": "candidate-local-family", "provenance": {
        "source_dataset_id": "dataset", "source_dataset_sha256": "dataset-sha", "source_episode_sha256": "episode-sha",
        "source_candidate_id": "original", "source_family_id": "family", "source_split": "TRAIN"}}
    assert source_family(plan, metadata) == "family"
    metadata["provenance"][field] = "changed"
    with pytest.raises(ValueError, match="source identity"):
        source_family(plan, metadata)


@pytest.mark.parametrize("verified,expected", [(True, "READY"), (False, "BLOCKED")])
def test_service_admission_uses_native_profile_and_rejects_unverified_import(tmp_path, verified, expected):
    from local_platform.generation.dataset import write_episode, publish_dataset
    from local_platform.generation.service import GenerationService
    recipe, metadata, arrays = source_fixture()
    recipe.update(id="test-native-augmentation", method="DEMO_AUGMENT", available=True,
                  execution={"python": sys.executable}, source_transfer_policy="SAME_BINDING")
    metadata.update(source_family_id="source-family", split="TRAIN")
    metadata["quality"]["accepted"] = True
    arrays.update(rewards=np.zeros(30, np.float32), terminated=np.r_[np.zeros(29, bool), True],
                  truncated=np.zeros(30, bool), sim_time_ns=np.arange(31, dtype=np.int64))
    path = write_episode(tmp_path / "source", "episode", arrays, metadata)
    service = GenerationService(SimpleNamespace(directory=tmp_path / "data", compute_lock=threading.Lock()), lambda: [recipe])
    publish_dataset(tmp_path / "source", service.datasets,
                    {"id": "source-dataset", "task_id": recipe["task_id"], "status": "READY", "native_success_verified": verified}, [path])
    plan = service.create_plan({"recipe_id": recipe["id"], "source_dataset_id": "source-dataset"})
    assert plan["status"] == expected, plan["reasons"]
    if not verified:
        assert any("自声明" in reason for reason in plan["reasons"])
    assert not service.list_jobs()["items"]
