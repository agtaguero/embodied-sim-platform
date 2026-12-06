import json
import base64
import io
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from local_platform.runs.api import mount_runs_api
from local_platform.runs.robocasa_evidence import robocasa_episodes, robocasa_video_response
from local_platform.runs.robocasa_observations import observations


def box(kind, payload):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


# Only the MP4 container finalization marker is inspected; frame decoding is separate.
VIDEO = box(b"ftyp", b"isom") + box(b"mdat", b"encoded frames") + box(b"moov", box(b"mvhd", b"metadata"))


@pytest.fixture
def trial(tmp_path):
    run = {"id": "r", "status": "running", "source_kind": "robocasa_serial_native",
           "episodes": 3, "seed": 7, "robocasa_serial_execution_id": "e", "robocasa_serial_stream_id": "s"}
    root = tmp_path / "runs" / run["id"]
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


def sampled_trial(trial):
    root, run, _ = trial
    request = root / "native/request.json"
    spec = json.loads(request.read_text())
    spec["native_identity"] = {"observation_schema": "robocasa-live-observations.v1"}
    for task in spec["configuration"]["tasks"]:
        task["max_steps"] = 200
    request.write_text(json.dumps(spec))
    image = io.BytesIO()
    Image.new("RGB", (256, 256), (200, 160, 40)).save(image, "JPEG")
    folder = root / "native/observations"
    folder.mkdir()
    frame = {"schema": "robocasa-observation-preview.v1", "task_id": "B", "episode_index": 0,
             "step": 5, "camera": "video.robot0_agentview_left",
             "jpeg_base64": base64.b64encode(image.getvalue()).decode()}
    (folder / "latest.json").write_text(json.dumps(frame))
    for name in ("A", "B"):
        (folder / name).mkdir()
        (folder / name / "episode-0000.json").write_text(json.dumps({
            "schema": "robocasa-observation-trajectory.v1", "task_id": name, "episode_index": 0,
            "source": "state.end_effector_position_relative", "frame": "robot_base", "units": "m",
            "points": [{"step": 0, "values": [1, 2, 3]}, {"step": 5, "values": [1, 2, 4]}],
        }))
    return root, run, folder, image.getvalue()


def test_sampled_snapshot_api_returns_owned_pixels_and_task_local_trajectory(trial):
    root, run, _, jpeg = sampled_trial(trial)
    app = FastAPI()
    mount_runs_api(app, SimpleNamespace(directory=root.parent.parent,
                                       store=SimpleNamespace(get=lambda _: run)))
    url = f"/api/runs/{run['id']}/observations"
    with TestClient(app) as client:
        response = client.get(url, params={"include_preview": "true"})
        data = response.json()
        assert response.headers["cache-control"] == "private, no-store"
        assert data["status"] == data["preview_status"] == "available"
        assert data["sequence_index"] == 2 and data["preview"]["episode_index"] == 0
        assert data["task_id"] == data["preview"]["task_id"] == "B"
        assert base64.b64decode(data["preview_url"].removeprefix("data:image/jpeg;base64,")) == jpeg
        prior = client.get(url, params={"sequence_index": 0}).json()
        assert prior["task_id"] == "A" and prior["preview_url"] is None
        assert prior["frame"] == "robot_base" and prior["units"] == "m"
        assert prior["points"][-1] == {"step": 5, "values": [1, 2, 4]}
        assert client.get(url, params={"sequence_index": 1}).json()["status"] == "unrecorded"
        assert client.get(url, params={"sequence_index": 3}).json()["status"] == "out_of_range"
        run["source_kind"] = "protocol_cases"
        assert client.get(url).status_code == 404


@pytest.mark.parametrize("status", ["running", "cancelled", "succeeded"])
def test_legacy_attempt_never_claims_step_samples(trial, status):
    root, run, _ = trial
    run["status"] = status
    data = observations(root, run, include_preview=True)
    assert data["status"] == data["preview_status"] == "unrecorded"
    assert data["points"] == [] and data["preview_url"] is None
    (root / "native/request.json").unlink()
    data = observations(root, run)
    assert data["status"] == ("waiting" if status == "running" else "unrecorded")


def test_observation_files_are_bounded_and_bound_to_the_requested_attempt(trial):
    root, run, folder, _ = sampled_trial(trial)
    path = folder / "B/episode-0000.json"
    saved = json.loads(path.read_text())
    for bad in (dict(saved, task_id="A"), dict(saved, points=[{"step": 201, "values": [1, 2, 3]}]),
                dict(saved, points=[{"step": 0, "values": [1, float("nan"), 3]}])):
        path.write_text(json.dumps(bad))
        data = observations(root, run, 2, include_preview=True)
        assert data["status"] == "invalid" and not data["points"]
        assert data["preview_status"] == "available"
    path.unlink()
    path.symlink_to(folder / "A/episode-0000.json")
    assert observations(root, run, 2)["status"] == "invalid"
    # Independent channels: loss of the camera does not mask a saved trajectory.
    path.unlink()
    path.write_text(json.dumps(saved))
    (folder / "latest.json").write_bytes(b" " * (256 * 1024 + 1))
    data = observations(root, run, include_preview=True)
    assert data["status"] == "available" and data["task_id"] == "B"
    assert data["preview_status"] == "invalid" and data["preview_url"] is None
    wrong = observations(root, {**run, "robocasa_serial_stream_id": "elsewhere"}, 0, include_preview=True)
    assert wrong["status"] == "invalid" and not wrong["points"] and wrong["preview_url"] is None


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


def test_list_reuses_settled_rollouts_until_an_entry_changes(trial, monkeypatch):
    from local_platform.runs import robocasa_evidence
    root, run, outputs = trial
    run["status"] = "failed"
    first = outputs("A")
    (first / "rollout_0_success.mp4").write_bytes(VIDEO)
    written = (first / "rollout_0_success.mp4").stat().st_ctime_ns
    monkeypatch.setattr(robocasa_evidence.time, "time_ns", lambda: written + 24 * 3600 * 10**9)
    monkeypatch.setattr(robocasa_evidence.time, "monotonic_ns", lambda: 0)
    checks = []
    original = robocasa_evidence._finalized_mp4
    monkeypatch.setattr(robocasa_evidence, "_finalized_mp4", lambda fd: checks.append(fd) or original(fd))

    def listed():
        return [(row["task_id"], row["episode_index"]) for row in robocasa_episodes(root, run)]

    assert listed() == listed() == [("A", 0)] and len(checks) == 2  # Entries written just now are rescanned.
    monkeypatch.setattr(robocasa_evidence.time, "monotonic_ns", lambda: 3 * 10**9)
    assert listed() == listed() == [("A", 0)] and len(checks) == 3
    pending = first / "rollout_1_failure.mp4"
    pending.write_bytes(VIDEO[:-1])
    assert listed() == [("A", 0)] and len(checks) == 5
    pending.write_bytes(VIDEO)
    assert listed() == [("A", 0), ("A", 1)] and len(checks) == 7
    assert robocasa_episodes(root, {**run, "robocasa_serial_stream_id": "other"}) == []
    (root / "native/request.json").unlink()
    assert listed() == []


def test_ownership_precedes_directory_listing_and_new_outputs_are_scanned_once(trial, monkeypatch):
    from local_platform.runs import robocasa_evidence

    root, run, outputs = trial
    clip = outputs("A") / "rollout_0_failure.mp4"
    clip.write_bytes(VIDEO)
    monkeypatch.setattr(robocasa_evidence.time, "time_ns", lambda: clip.stat().st_ctime_ns)
    scanned = []
    timestamp = robocasa_evidence._timestamp
    monkeypatch.setattr(robocasa_evidence, "_timestamp", lambda directory: scanned.append(directory) or timestamp(directory))
    assert robocasa_episodes(root, {**run, "id": "another-run"}) == []
    assert not scanned
    assert [r["task_id"] for r in robocasa_episodes(root, run)] == ["A"]
    assert len(scanned) == 1


def test_transient_clip_metadata_read_leaves_other_owned_progress_available(trial, monkeypatch):
    from local_platform.runs import robocasa_evidence

    root, run, outputs = trial
    (outputs("A") / "rollout_0_failure.mp4").write_bytes(VIDEO)
    (outputs("B") / "rollout_0_success.mp4").write_bytes(VIDEO)
    real = robocasa_evidence.os.stat

    def unavailable(path, *args, **kwargs):
        if path == "rollout_0_failure.mp4" and kwargs.get("dir_fd") is not None:
            real(path, *args, **kwargs)
            raise PermissionError("metadata temporarily unavailable")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(robocasa_evidence.os, "stat", unavailable)
    assert [r["task_id"] for r in robocasa_episodes(root, run)] == ["B"]
    monkeypatch.setattr(robocasa_evidence.os, "stat", real)
    assert [r["task_id"] for r in robocasa_episodes(root, run)] == ["A", "B"]


def test_settled_partial_rollout_listing_retries_after_a_read_failure(trial, monkeypatch):
    import errno
    from local_platform.runs import robocasa_evidence

    root, run, outputs = trial
    for name in ("A", "B"):
        (outputs(name) / "rollout_0_success.mp4").write_bytes(VIDEO)
    run["status"] = "failed"
    monkeypatch.setattr(robocasa_evidence, "_SETTLED_NS", 0)
    read = robocasa_evidence._finalized_mp4
    checks = []

    def fail_first(fd):
        checks.append(fd)
        if len(checks) == 1:
            raise OSError(errno.EMFILE, "file descriptor budget exhausted")
        return read(fd)

    monkeypatch.setattr(robocasa_evidence, "_finalized_mp4", fail_first)
    assert [row["task_id"] for row in robocasa_episodes(root, run)] == ["B"]
    assert [row["task_id"] for row in robocasa_episodes(root, run)] == ["A", "B"]
    assert [row["task_id"] for row in robocasa_episodes(root, run)] == ["A", "B"]
    assert len(checks) == 4


def test_settled_truncated_clip_is_rechecked_only_when_it_changes(trial, monkeypatch):
    from local_platform.runs import robocasa_evidence

    root, run, outputs = trial
    run["status"] = "cancelled"
    clip = outputs("A") / "rollout_0_success.mp4"
    clip.write_bytes(VIDEO[:-4])
    monkeypatch.setattr(robocasa_evidence, "_SETTLED_NS", 0)
    checked = []
    original = robocasa_evidence._finalized_mp4
    def verify(fd):
        checked.append(1)
        return original(fd)
    monkeypatch.setattr(robocasa_evidence, "_finalized_mp4", verify)
    assert robocasa_episodes(root, run) == robocasa_episodes(root, run) == []
    assert len(checked) == 1
    clip.write_bytes(VIDEO)
    assert len(robocasa_episodes(root, run)) == 1
