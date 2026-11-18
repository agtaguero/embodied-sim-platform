import json

import pytest

from local_platform.robodojo.contracts import sealed
from local_platform.robodojo.results import CAMERAS, collect, execution_errors


@pytest.fixture
def evaluation(tmp_path):
    directory = tmp_path / "native-results"
    directory.mkdir()
    spec = {"cwd": str(tmp_path), "result_directory": str(directory), "requested_cases": 2,
            "configuration_id": "stack_bowls", "eval_seed": 0, "run_id": "fixture", "budget_kind": "custom"}
    inventory = sealed({"provenance": "verified_remote_inventory", "configuration_id": "stack_bowls",
                        "eval_seed": 0, "candidates": [
                            {"layout_id": i, "relative_path": f"Assets/layout_{i + 4}.json", "sha256": str(i) * 64}
                            for i in range(3)]})
    native = {"eval_time": 2, "success_rate": 0.5, "score": 62.5, "details": {
        "0": {"layout_id": 2, "success": True, "score": 1.0},
        "1": {"layout_id": 0, "success": False, "score": 0.25}}}
    return spec, inventory, directory, native


def read(evaluation, *, returncode=0, errors=None):
    spec, inventory, directory, native = evaluation
    (directory / "_result.json").write_text(json.dumps(native))
    return collect(spec, inventory, returncode=returncode, errors=errors or {"count": 0, "examples": []})


def test_native_metrics_layout_mapping_and_camera_evidence(evaluation):
    _, _, directory, _ = evaluation
    for index, tag in ((0, "success"), (1, "fail")):
        for camera in CAMERAS:
            (directory / f"episode_{index:07d}_{camera}_{tag}.mp4").write_bytes(b"fixture-not-a-real-video")
    result = read(evaluation)
    assert result["status"] == "completed"
    assert result["successes"] == result["task_failures"] == 1
    assert result["native_result"]["score"] == 62.5
    assert result["cases"][0]["layout_path"] == "Assets/layout_6.json"
    assert set(result["cases"][1]["videos"]) == set(CAMERAS)
    assert result["video_files_complete"]
    assert not result["video_decode_validated"] and not result["official_score_available"]


def test_zero_exit_and_partial_results_do_not_claim_completion(evaluation):
    native = evaluation[3]
    native.update(eval_time=1, success_rate=1, score=100)
    native["details"].pop("1")
    result = read(evaluation)
    assert result["status"] == "incomplete" and result["task_failures"] == 0
    assert result["cases"][0]["missing_cameras"] == list(CAMERAS)
    assert not result["video_files_complete"]


@pytest.mark.parametrize("returncode, errors", [(139, {"count": 0, "examples": []}),
                                               (0, {"count": 1, "examples": ["ValueError: bad action"]})])
def test_execution_errors_are_separate_from_native_failures(evaluation, returncode, errors):
    result = read(evaluation, returncode=returncode, errors=errors)
    assert result["status"] == "execution_failed"
    assert result["task_failures"] == 1 and result["execution_errors"] == errors


@pytest.mark.parametrize("change", ["aggregate", "count", "duplicate", "foreign_layout", "success_type"])
def test_inconsistent_native_results_are_rejected(evaluation, change):
    native = evaluation[3]
    if change == "aggregate":
        native["score"] = 100
    elif change == "count":
        native["eval_time"] = 1
    elif change == "duplicate":
        native["details"]["1"]["layout_id"] = 2
    elif change == "foreign_layout":
        native["details"]["1"]["layout_id"] = 3
    else:
        native["details"]["1"]["success"] = "false"
    with pytest.raises(ValueError):
        read(evaluation)


def test_missing_result_and_missing_video_are_explicit(evaluation):
    spec, inventory, _, _ = evaluation
    result = collect(spec, inventory, returncode=0, errors={"count": 0, "examples": []})
    assert result["status"] == "incomplete" and result["evaluated_cases"] == 0
    assert result["native_result"] is None and not result["video_files_complete"]
    assert not read(evaluation)["video_files_complete"]


def test_video_symlink_is_not_accepted_as_case_evidence(evaluation, tmp_path):
    target = tmp_path / "unrelated.mp4"
    target.write_bytes(b"other-run")
    (evaluation[2] / "episode_0000000_cam_head_success.mp4").symlink_to(target)
    with pytest.raises(ValueError, match="regular file"):
        read(evaluation)


def test_results_cannot_be_attached_to_a_different_frozen_seed(evaluation):
    evaluation[0]["eval_seed"] = 1
    with pytest.raises(ValueError, match="layout identity"):
        read(evaluation)


def test_live_process_cannot_publish_terminal_results(evaluation):
    with pytest.raises(ValueError, match="process exits"):
        read(evaluation, returncode=None)


def test_exception_examples_are_bounded_without_losing_count(tmp_path):
    log = tmp_path / "native.log"
    log.write_text("unrelated warning\n" + "[Eval] unhandled exception during reset/run_eval: ValueError: x\n" * 20)
    result = execution_errors(log)
    assert result["count"] == 20 and len(result["examples"]) == 16
    assert result["examples"][0] == "ValueError: x"


def test_marker_and_chained_traceback_count_once(tmp_path):
    log = tmp_path / "native.log"
    log.write_text("""[Eval] unhandled exception during reset/run_eval: RuntimeError: native error
Traceback (most recent call last):
  File "native.py", line 1, in reset
    read_asset()
FileNotFoundError: missing asset

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "native.py", line 2, in reset
    raise RuntimeError('native error')
RuntimeError: native error
[Warning] ordinary Kit shutdown warning
Traceback (most recent call last):
  File "native.py", line 3, in close
    close()
OSError: independent shutdown failure
""")
    assert execution_errors(log) == {"count": 2, "examples": [
        "RuntimeError: native error", "OSError: independent shutdown failure"]}


def test_gym_traceback_followed_by_native_marker_is_one_exception(tmp_path):
    log = tmp_path / "native.log"
    trace = 'Traceback (most recent call last):\n  File "gym.py", line 1, in make\nTypeError: missing object metadata\n'
    log.write_text(trace + '[Eval] unhandled exception during reset/run_eval: TypeError: missing object metadata\n' + trace)
    assert execution_errors(log) == {"count": 1, "examples": ["TypeError: missing object metadata"]}


def test_native_unstable_count_stays_outside_scored_episodes(evaluation):
    _, _, directory, _ = evaluation
    (directory.parent / "_resume_fixture.json").write_text(json.dumps({
        "run_id": "fixture", "task_name": "stack_bowls", "eval_seed": 0, "unstable_nums": 3}))
    result = read(evaluation)
    assert result["native_unstable_count"] == 3
    assert result["evaluated_cases"] == result["successes"] + result["task_failures"] == 2
