"""The same list, detail and media URLs used by the workbench during a real attempt."""
import hashlib
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.native.live_progress import EpisodeProgress
from local_platform.runs import live_episodes
from local_platform.runs.api import mount_run_queries
from tests.control_plane.test_robocasa_run_evidence import VIDEO


def attempt(tmp_path, namespace):
    run = {"id": "0123456789abcdef", "status": "running", "source_kind": namespace + "_native",
           "episodes": 3, "seed": 7, "max_steps": 20, "task_id": "sample",
           namespace + "_execution_id": "execution", namespace + "_stream_id": "stream"}
    directory = tmp_path / "runs" / run["id"] / "native"
    directory.mkdir(parents=True)
    (directory / "processes.json").write_text(json.dumps({"context": {
        "run_id": run["id"], "execution_id": "execution", "stream_id": "stream"}}))
    app = FastAPI()
    store = SimpleNamespace(get=lambda _: run, page=lambda *_: {"items": [run]})
    mount_run_queries(app, lambda: store, tmp_path)
    return run, directory, TestClient(app)


@pytest.mark.parametrize("family", ["libero", "robotwin_serial", "simpler"])
def test_live_round_trip_precedes_frozen_publication(tmp_path, family, monkeypatch):
    run, directory, client = attempt(tmp_path, family)
    path = "/api/runs/" + run["id"]
    progress = EpisodeProgress(directory)
    progress.step("sample", 0, 0)
    initial = client.get(path).json()
    assert initial["completed_episodes"] == 0
    if family == "libero":
        assert initial["current_episode"] == {"task_id": "sample", "episode_index": 0, "step": 0}
    video = directory / "episode.mp4"
    video.write_bytes(VIDEO)
    progress.completed("sample", 0, False, video=video, camera="agentview")
    progress.step("sample", 1, 0)
    detail = client.get(path).json()
    assert detail["status"] == "running" and "result" not in detail
    assert detail["native_episodes"][0]["success"] is False
    assert client.get("/api/runs").json()["items"][0]["completed_episodes"] == detail["completed_episodes"] == 1
    url = detail["native_episodes"][0]["video_url"]
    checksum = Mock(wraps=hashlib.sha256)
    monkeypatch.setattr(live_episodes, "hashlib", SimpleNamespace(sha256=checksum))
    clip = client.get(url, headers={"Range": "bytes=0-7"})
    assert clip.status_code == 206 and clip.content == VIDEO[:8]
    assert client.get(url, headers={"Range": "bytes=8-15"}).content == VIDEO[8:16]
    checksum.assert_called_once()
    # An in-flight append cannot remove the already completed prefix.
    with (directory / "live-episodes.jsonl").open("ab") as stream:
        stream.write(b'{"run_id":')
    run["status"] = "cancelled"
    assert client.get(path).json()["completed_episodes"] == 1
    assert "current_episode" not in client.get(path).json()
    lookup = live_episodes._CLIP_DIGESTS.get
    def changed_after_lookup(key, load):
        value = lookup(key, load)
        video.write_bytes(b"x" * len(VIDEO))
        return value
    with monkeypatch.context() as patch:
        patch.setattr(live_episodes._CLIP_DIGESTS, "get", changed_after_lookup)
        assert client.get(url).status_code == 404
    assert client.get(url).status_code == 404
    assert checksum.call_count == 2
    run.update(status="succeeded", result={"cases": [{"case_id": "fixed-case"}]})
    assert "native_episodes" not in client.get(path).json()
    assert client.get(url, follow_redirects=False).headers["location"].endswith("/cases/fixed-case/videos/agentview")


def test_ownership_and_unfinished_episode_are_not_counted(tmp_path):
    run, directory, client = attempt(tmp_path, "libero")
    progress = EpisodeProgress(directory)
    progress.completed("sample", 0, True)
    run["libero_stream_id"] = "different"
    listed = client.get("/api/runs").json()["items"][0]
    assert listed["completed_episodes"] == 0 and "another attempt" in listed["progress_error"]
    run["libero_stream_id"] = "stream"
    progress.step("sample", 1, 0)
    detail = client.get("/api/runs/" + run["id"]).json()
    assert detail["completed_episodes"] == 1 and detail["native_episodes"][0]["video_url"] is None


def native_records(run, directory, mode):
    if mode == "dojo":
        dest = directory / "eval_result/RoboDojo/sample/Pi_05/arx_x5/7_sim-platform" / run["id"]
        dest.mkdir(parents=True)
        (dest / "_result.json").write_text(json.dumps({"eval_time": 1, "details": {"0": {"success": True}}}))
        names = [f"episode_0000000_{camera}_success.mp4" for camera in ("cam_head", "cam_left_wrist", "cam_right_wrist")]
    elif mode == "ppo":
        dest = directory / "test_videos"
        dest.mkdir()
        (dest / "trajectory.json").write_text(json.dumps({"env_info": {"env_id": "sample"}, "episodes": [
            {"episode_id": 0, "success": True, "elapsed_steps": 20}]}))
        names = ["0.mp4"]
    else:
        dest = directory
        (dest / "episode-0.json").write_text(json.dumps({"episode_index": 0, "success_at_end": True, "steps": 20}))
        names = ["0.mp4"]
    for name in names:
        (dest / name).write_bytes(VIDEO)
    (dest / "1.mp4").write_bytes(VIDEO)
    return dest, names


@pytest.mark.parametrize("mode", ["dojo", "ppo", "visual"])
def test_existing_native_records_supply_only_closed_episodes(tmp_path, mode):
    run, directory, client = attempt(tmp_path, "robodojo" if mode == "dojo" else "maniskill")
    dest, names = native_records(run, directory, mode)
    result = client.get("/api/runs/" + run["id"]).json()
    assert result["completed_episodes"] == 1 and result["native_episodes"][0]["success"]
    urls = result["native_episodes"][0]["video_urls"]
    assert len(urls) == len(names)
    assert all(client.get(url).content == VIDEO for url in urls.values())
    if mode == "ppo":
        (dest / "trajectory.json").write_text("")
        partial = client.get("/api/runs/" + run["id"]).json()
        assert partial["completed_episodes"] == 1 and partial["native_episodes"] == result["native_episodes"]
        assert partial["progress_error"] and client.get(urls["native_render"]).status_code == 404


def test_closed_corrupt_journal_line_preserves_only_the_verified_prefix(tmp_path):
    run, directory, client = attempt(tmp_path, "libero")
    EpisodeProgress(directory).completed("sample", 0, True)
    with (directory / "live-episodes.jsonl").open("ab") as log:
        log.write(b"incomplete json\n")
    result = client.get("/api/runs/" + run["id"]).json()
    assert result["completed_episodes"] == 1 and result["native_episodes"][0]["success"]
    assert result["progress_error"]


def test_poll_reads_the_complete_prefix_when_the_journal_grows(tmp_path, monkeypatch):
    run, directory, _ = attempt(tmp_path, "libero")
    progress = EpisodeProgress(directory)
    progress.completed("sample", 0, True)
    root = tmp_path / "runs"
    assert live_episodes.live_progress(root, run, detail=True)["completed_episodes"] == 1
    progress.completed("sample", 1, False)
    journal = (directory / "live-episodes.jsonl").stat()
    original = os.fstat

    def append_after_snapshot(fd):
        info = original(fd)
        if os.path.samestat(journal, info) and progress.sequence == 2:
            progress.completed("sample", 2, True)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", append_after_snapshot)
        result = live_episodes.live_progress(root, run, detail=True)
    assert "progress_error" not in result
    assert [row["success"] for row in result["native_episodes"]] == [True, False]
    assert live_episodes.live_progress(root, run, detail=False)["completed_episodes"] == 3


def test_optional_step_read_keeps_only_the_current_attempt_and_episode(tmp_path):
    run, directory, _ = attempt(tmp_path, "libero")
    progress = EpisodeProgress(directory)
    progress.step("sample", 0, 0)
    root = tmp_path / "runs"
    first = live_episodes.live_progress(root, run, detail=True)
    (directory / "live-step.json").write_bytes(b"{")
    assert live_episodes.live_progress(root, run, detail=True) == first
    (directory / "live-step.json").unlink()
    assert live_episodes.live_progress(root, run, detail=True) == first
    owner = directory / "processes.json"
    record = json.loads(owner.read_bytes())
    run["libero_stream_id"] = record["context"]["stream_id"] = "new-stream"
    owner.write_text(json.dumps(record))
    assert live_episodes.live_progress(root, run, detail=True) == {"completed_episodes": 0}
    run["libero_stream_id"] = record["context"]["stream_id"] = "stream"
    owner.write_text(json.dumps(record))
    progress.completed("sample", 0, True)
    next_episode = live_episodes.live_progress(root, run, detail=True)
    assert next_episode["completed_episodes"] == 1 and "current_episode" not in next_episode
    assert "progress_error" not in next_episode
