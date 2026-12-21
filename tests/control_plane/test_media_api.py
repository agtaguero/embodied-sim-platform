import json
import hashlib

import pytest

from local_platform.runs.media_api import read_manifest
from local_platform.runs.models import RunCreate
from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def media_run(tmp_path):
    app = create_app(tmp_path / "data")
    with authenticated_client(app) as client:
        spec = RunCreate(benchmark_id="classic-control", task_id="CartPole-v1", backend_id="cpu",
                         episodes=1, max_steps=100, capture_mode="video").model_dump()
        manager = app.state.manager
        run, _ = manager.store.create(spec, {}, None)
        run = manager.store.update(run["id"], status="running")
        directory = manager.directory / "runs" / run["id"]
        directory.mkdir(parents=True)
        (directory / "preview.jpg").write_bytes(b"\xff\xd8test-preview\xff\xd9")
        # Transport fixture, not a codec/renderer correctness test.
        (directory / "episode-0001.mp4").write_bytes(bytes(range(256)))
        manifest = {"mode": "video", "status": "complete", "frame_count": 20,
                    "latest_frame": {"file": "preview.jpg", "episode": 1, "step": 50, "sequence": 20},
                    "clips": [{"episode": 1, "file": "episode-0001.mp4", "frames": 20, "fps": 20.0,
                               "duration_seconds": 1.0, "width": 640, "height": 480}]}
        (directory / "media.json").write_text(json.dumps(manifest))
        yield client, run, directory, manifest


def test_video_supports_seek_and_preview_is_not_cached(media_run):
    client, run, directory, manifest = media_run
    base = f"/api/runs/{run['id']}"
    assert client.get(base + "/media").json()["clips"] == manifest["clips"]
    response = client.get(base + "/artifacts/episode-0001.mp4", headers={"Range": "bytes=30-59"})
    assert response.status_code == 206
    assert response.content == bytes(range(30, 60))
    assert response.headers["content-range"] == "bytes 30-59/256"
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["content-disposition"].startswith("inline;")
    frame = client.get(base + "/artifacts/preview.jpg")
    assert frame.content == (directory / "preview.jpg").read_bytes()
    assert frame.headers["cache-control"] == "no-store"
    assert frame.headers["content-type"] == "image/jpeg"


def test_uncommitted_video_is_not_exposed_and_cancel_preserves_finished_clips(media_run):
    client, run, directory, manifest = media_run
    (directory / "episode-0002.mp4").write_bytes(b"unfinished")
    (directory / "episode-0001.tmp.mp4").write_bytes(b"unfinished")
    base = f"/api/runs/{run['id']}"
    assert client.get(base + "/artifacts/episode-0002.mp4").status_code == 404
    assert client.get(base + "/artifacts/episode-0001.tmp.mp4").status_code == 404
    client.app.state.manager.store.update(run["id"], status="cancelled")
    data = client.get(base + "/media").json()
    assert data["status"] == "interrupted"
    assert len(data["clips"]) == 1
    assert client.get(base + "/artifacts/episode-0001.mp4").status_code == 200


def test_symlinks_and_manifest_path_injection_are_rejected(media_run, tmp_path):
    client, run, directory, manifest = media_run
    private = tmp_path / "private.mp4"
    private.write_bytes(b"private")
    video = directory / "episode-0001.mp4"
    video.unlink()
    video.symlink_to(private)
    base = f"/api/runs/{run['id']}"
    assert client.get(base + "/artifacts/episode-0001.mp4").status_code == 404
    assert client.get(base + "/media").json()["status"] == "error"
    manifest["clips"][0]["file"] = "../private.mp4"
    (directory / "media.json").write_text(json.dumps(manifest))
    assert client.get(base + "/media").json()["status"] == "error"


def test_success_requires_all_requested_media_and_coherent_timing(media_run):
    _, run, directory, manifest = media_run
    assert read_manifest(directory, run, require_complete=True)["status"] == "complete"
    manifest["clips"] = []
    (directory / "media.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="所有回合"):
        read_manifest(directory, run, require_complete=True)
    manifest["status"] = "recording"
    (directory / "media.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="未完成"):
        read_manifest(directory, run, require_complete=True)
    (directory / "media.json").unlink()
    with pytest.raises(ValueError, match="未生成"):
        read_manifest(directory, run, require_complete=True)


def test_long_recording_respects_the_frozen_episode_step_limit(media_run):
    _, run, directory, manifest = media_run
    spec = RunCreate(benchmark_id="maniskill", backend_id="sapien", task_id="PickCube-v1",
                     max_steps=20_000, capture_mode="video")
    manifest["latest_frame"]["step"] = spec.max_steps
    (directory / "media.json").write_text(json.dumps(manifest))
    long_run = {**run, "max_steps": spec.max_steps}
    assert read_manifest(directory, long_run, require_complete=True)["latest_frame"]["step"] == 20_000
    with pytest.raises(ValueError, match="冻结配置"):
        read_manifest(directory, run, require_complete=True)
    manifest["latest_frame"]["step"] += 1
    (directory / "media.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        read_manifest(directory, long_run, require_complete=True)


def test_legacy_run_has_disabled_media_and_capture_mode_is_allowlisted(tmp_path):
    assert read_manifest(tmp_path, {"status": "succeeded"})["status"] == "disabled"
    with pytest.raises(ValueError):
        RunCreate(benchmark_id="classic-control", task_id="CartPole-v1", backend_id="cpu", capture_mode="shell")


def test_action_trace_requires_completed_report_and_matching_content(media_run):
    client, run, directory, _ = media_run
    content = b'{"test_fixture":true,"not_a_native_model_result":true}\n'
    path = directory / "policy-actions.jsonl"
    path.write_bytes(content)
    url = f"/api/runs/{run['id']}/artifacts/policy-actions.jsonl"
    trace = {"file": path.name, "schema": "libero-executed-actions.v1", "rows": 1,
             "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    store = client.app.state.manager.store
    store.update(run["id"], result={"provenance": {"action_trace": trace}})
    assert client.get(url).status_code == 404  # Running or interrupted files are never final artifacts.
    store.update(run["id"], status="succeeded")
    response = client.get(url)
    assert response.status_code == 200 and response.content == content
    assert response.headers["content-type"] == "application/x-ndjson"
    path.write_bytes(b"tampered" + content)
    assert client.get(url).status_code == 404
    path.unlink()
    path.symlink_to(directory / "worker.log")
    (directory / "worker.log").write_bytes(content)
    assert client.get(url).status_code == 404
