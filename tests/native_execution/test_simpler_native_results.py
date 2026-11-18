import json
from pathlib import Path

import pytest

from local_platform.simpler_execution.native import SOURCE_REVISION, TABLE_TASKS, invocation
from local_platform.simpler_execution.results import collect


@pytest.fixture
def result(tmp_path):
    config = {"task": TABLE_TASKS[0], "checkpoint_id": "octo-small", "init_rng": 0, "episodes": 2}
    spec = {"cwd": str(tmp_path), "configuration": config, "policy_identity": "fixture"}
    value = {"schema": "simpler-native-result.v1", "configuration": config,
             "source_revision": SOURCE_REVISION, "policy_identity": "fixture", "execution_errors": 0,
             "native_argv": invocation(config["task"], config["checkpoint_id"], 0, episodes=2, logging_dir=tmp_path / "native-results"),
             "successes": [True, False], "native_average_success": .5}
    (tmp_path / "native-result.json").write_text(json.dumps(value))
    folder = tmp_path / "native-results" / "fixture-only"
    (folder / "actions").mkdir(parents=True)
    for index, outcome in enumerate(("success", "failure")):
        (folder / f"{outcome}_obj_episode_{index}_fixture.mp4").write_bytes(b"fixture-not-decodable")
        (folder / "actions" / f"{outcome}_obj_episode_{index}_fixture.png").write_bytes(b"fixture-not-an-image")
    return spec, value, folder


def test_outcomes_are_linked_to_exact_native_episode_evidence(result):
    spec, _, _ = result
    collected = collect(spec, exit_code=0)
    assert collected["metrics"] == {"success": .5}
    assert [row["native_episode_id"] for row in collected["cases"]] == [0, 1]
    assert [row["success"] for row in collected["cases"]] == [True, False]
    assert all(row["video"]["sha256"] and row["action_plot"]["sha256"] for row in collected["cases"])
    assert not collected["video_decode_verified"] and not collected["official_score_comparable"]


@pytest.mark.parametrize("change", ["identity", "mean", "partial", "duplicate", "missing_video", "missing_plot", "wrong_outcome", "symlink", "exit"])
def test_partial_or_inconsistent_evidence_never_counts_as_completed(result, change, tmp_path):
    spec, value, folder = result
    if change == "identity": value["policy_identity"] = "different"
    if change == "mean": value["native_average_success"] = 1
    if change == "partial": value["successes"] = [True]
    if change == "duplicate": (folder / "success_obj_episode_0_duplicate.mp4").write_bytes(b"duplicate")
    if change == "missing_video": (folder / "failure_obj_episode_1_fixture.mp4").unlink()
    if change == "missing_plot": (folder / "actions/success_obj_episode_0_fixture.png").unlink()
    if change == "wrong_outcome": (folder / "failure_obj_episode_1_fixture.mp4").rename(folder / "success_obj_episode_1_fixture.mp4")
    if change == "symlink":
        path = folder / "success_obj_episode_0_fixture.mp4"
        path.rename(tmp_path / "external.mp4")
        path.symlink_to(tmp_path / "external.mp4")
    (Path(spec["cwd"]) / "native-result.json").write_text(json.dumps(value))
    with pytest.raises((ValueError, FileNotFoundError)):
        collect(spec, exit_code=3 if change == "exit" else 0)


@pytest.mark.parametrize("robot", ["Google Robot", "WidowX"])
def test_matching_full_invocation_and_cancelled_prefix_use_native_last_step(tmp_path, robot):
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.simpler_execution import matching
    from local_platform.simpler_execution.results import grid_cases

    descriptor = get_protocol(matching.PROTOCOL)
    config = next(c for c in descriptor["configurations"] if c["groups"]["robot"] == robot)
    preset = matching.presets(Path(__file__).resolve().parents[2], [config])[config["id"]]
    grid = preset["reset_grid"]
    request = {"task": config["task_id"], "model_id": "fixture", "init_rng": 4, "episodes": 1, "preset": preset}
    spec = {"configuration": request, "cwd": str(tmp_path), "policy_identity": "fixture"}
    values = {"native_episode_id": 0} if robot == "WidowX" else {"object_xy": [grid["obj_init_x_range"][0], grid["obj_init_y_range"][0]]}
    receipt = {**values, "success": False, "episode_index": 0, "robot_init_quat": grid["robot_init_rot_quat_center"],
               "robot_init_xy": [grid["robot_init_x_range"][0], grid["robot_init_y_range"][0]]}
    path = tmp_path / "episode-0000.json"
    path.write_text(json.dumps(receipt))
    folder = tmp_path / "native-results/episode-0000/native"
    (folder / "actions").mkdir(parents=True)
    suffix = "episode_0" if robot == "WidowX" else "_".join(map(str, receipt["object_xy"]))
    stem = f"failure_obj_{suffix}_grasped_True"
    (folder / (stem + ".mp4")).write_bytes(b"fixture-video")
    (folder / "actions" / (stem + ".png")).write_bytes(b"fixture-plot")
    partial = grid_cases(spec)
    assert partial[0]["success"] is False and partial[0]["camera"] == preset["env_kwargs"]["rgb_overlay_cameras"][0]
    value = {"schema": "simpler-native-result.v1", "configuration": request, "source_revision": SOURCE_REVISION,
             "policy_identity": "fixture", "execution_errors": 0, "successes": [False], "native_average_success": 0.0,
             "native_argv": matching.invocation(preset, "fixture", tmp_path / "native-results")}
    (tmp_path / "native-result.json").write_text(json.dumps(value))
    result = collect(spec, exit_code=0)
    assert result["metrics"]["success"] == 0 and result["cases"] == partial
    path.write_text(json.dumps({**receipt, "robot_init_xy": [100., 100.]}))
    with pytest.raises(ValueError, match="placement"):
        collect(spec, exit_code=0)
