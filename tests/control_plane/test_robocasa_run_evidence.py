import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.runs.robocasa_evidence import robocasa_episodes, robocasa_video_response


def box(kind, payload):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


# Only the MP4 container finalization marker is inspected; frame decoding is separate.
VIDEO = box(b"ftyp", b"isom") + box(b"mdat", b"encoded frames") + box(b"moov", box(b"mvhd", b"metadata"))


@pytest.fixture
def trial(tmp_path):
    run = {"id": "r", "status": "running", "source_kind": "robocasa_serial_native",
           "episodes": 3, "seed": 7, "robocasa_serial_execution_id": "e", "robocasa_serial_stream_id": "s"}
    root = tmp_path / run["id"]
    native = root / "native"
    native.mkdir(parents=True)
    (native / "request.json").write_text(json.dumps({
        "ownership": {"execution_id": "e", "run_id": "r", "stream_id": "s"},
        "configuration": {"split": "pretrain", "eval_seed": 7,
                          "tasks": [{"task_id": "A", "episodes": 2}, {"task_id": "B", "episodes": 1}]}}))
    def outputs(task):
        path = native / "evals_1.5" / "pretrain" / task / "2026-11-20-16-11"
        path.mkdir(parents=True, exist_ok=True)
        return path
    return root, run, outputs


@pytest.mark.parametrize("status", ["running", "cancelled", "failed"])
def test_open_native_sequence_shows_only_closed_unambiguous_rollouts(trial, status):
    root, run, outputs = trial
    run["status"] = status
    first, second = outputs("A"), outputs("B")
    (first / "rollout_0_success.mp4").write_bytes(VIDEO)
    pending = first / "rollout_1_failure.mp4"
    pending.write_bytes(VIDEO[:-1])
    (first / "rollout_9_failure.mp4").write_bytes(VIDEO)
    (second / "rollout_0_failure.mp4").write_bytes(VIDEO)

    def summary():
        return [(v["task_id"], v["episode_index"], v["sequence_index"], v["success"])
                for v in robocasa_episodes(root, run)]
    assert summary() == [("A", 0, 0, True), ("B", 0, 2, False)]
    pending.write_bytes(VIDEO)
    assert len(summary()) == 3
    (first / "rollout_1_success.mp4").write_bytes(VIDEO)
    assert len(summary()) == 2
    (first.parent / "2026-11-20-16-12").mkdir()
    assert summary() == [("B", 0, 2, False)]


def test_missing_foreign_or_malformed_request_is_not_progress(trial):
    root, run, outputs = trial
    (outputs("A") / "rollout_0_success.mp4").write_bytes(VIDEO)
    assert robocasa_episodes(root, {**run, "robocasa_serial_execution_id": "other"}) == []
    request = root / "native/request.json"
    for data in ('[]', '{"configuration":', '{"ownership":null}'):
        request.write_text(data)
        assert robocasa_episodes(root, run) == []
    request.unlink()
    assert robocasa_episodes(root, run) == []


def test_links_and_traversal_cannot_serve_other_artifacts(trial, tmp_path):
    root, run, outputs = trial
    clip = outputs("A") / "rollout_0_success.mp4"
    private = tmp_path / "private.mp4"
    private.write_bytes(VIDEO)
    clip.symlink_to(private)
    assert robocasa_episodes(root, run) == []
    with pytest.raises(ValueError):
        robocasa_video_response(root, run, "A", 0)
    with pytest.raises(ValueError):
        robocasa_video_response(root, run, "../../../private.mp4", 0)
    clip.unlink()
    clip.hardlink_to(private)
    assert robocasa_episodes(root, run) == []
    clip.unlink()
    clip.write_bytes(VIDEO)
    relocated = tmp_path / "elsewhere"
    clip.parent.rename(relocated)
    clip.parent.symlink_to(relocated, target_is_directory=True)
    assert robocasa_episodes(root, run) == []


def test_stream_range_is_bound_to_the_checked_file(trial):
    root, run, outputs = trial
    clip = outputs("A") / "rollout_0_success.mp4"
    clip.write_bytes(VIDEO)
    application = FastAPI()

    @application.get("/video")
    def serve():
        response = robocasa_video_response(root, run, "A", 0)
        clip.unlink()
        clip.write_bytes(b"other file")
        return response

    with TestClient(application) as client:
        response = client.get("/video", headers={"Range": "bytes=0-7"})
    assert response.status_code == 206
    assert response.content == VIDEO[:8]
    assert response.headers["content-type"] == "video/mp4"
