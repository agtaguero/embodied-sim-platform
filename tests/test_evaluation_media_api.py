"""Synthetic ledger/media transport fixtures; no native engine or model runs."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_media import mount_evaluation_media_api
from local_platform.robocasa_execution.artifacts import EpisodeArtifacts
from test_robotwin_execution_service import service as robotwin_service
from test_robocasa_execution_service import service as robocasa_service
from test_robotwin_candidate_runner import Native, Policy


class FakeMedia:
    """Only byte-range transport: bytes are intentionally not an encoded video."""
    last_step = 1
    def __init__(self, directory, **kwargs):
        self.directory, self.options = Path(directory), kwargs

    def capture(self, *args, **kwargs):
        pass

    def finish(self, complete):
        folder = self.directory
        folder.mkdir(parents=True, exist_ok=True)
        video, preview = bytes(range(256)), b"synthetic-jpeg-transport"
        def artifact(name, data):
            (folder / name).write_bytes(data)
            return {"file": name, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        document = {"schema": "native-evaluation-media.v1", "mode": "video", "camera": self.options["camera"],
                    "outer_run_id": self.options["outer_run_id"], "partial": not complete,
                    "status": "complete" if complete else "interrupted", "frame_count": 2,
                    "clips": [{**artifact("episode-0001.mp4", video), "episode": 1, "frames": 2, "fps": 10.,
                               "duration_seconds": .2, "width": 32, "height": 24}],
                    "latest_frame": {**artifact("preview.jpg", preview), "episode": 1, "step": self.last_step, "sequence": 2}}
        raw = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
        (folder / "media.json").write_bytes(raw)
        return {"status": document["status"], "camera": document["camera"], "partial": not complete,
                "manifest": {"path": str(folder / "media.json"), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}}


def invocation(service, benchmark, execution, stream):
    run, _ = service.store.create({"benchmark_id": benchmark, "source_kind": "robotwin_native" if benchmark == "robotwin" else "robocasa_native_stream",
        benchmark + "_execution_id": execution["id"], benchmark + "_stream_id": stream, "task_id": "fixture-task",
        "capture_mode": "video", "episodes": 100, "max_steps": 4350}, {}, None)
    service.store.update(run["id"], status="succeeded")
    with service.store.lock, service.store.db:
        service.store.db.execute(f"INSERT INTO {benchmark}_stream_runs(run_id,execution_id,stream_id,created_at,request,status) VALUES(?,?,?,?,?,?)",
                                (run["id"], execution["id"], stream, run["created_at"], "{}", "succeeded"))
    return run["id"]


def rc_attempt(service, stream, owner, *, partial=False):
    context = service.ledger.context(stream)
    attempt = f"attempt-{context['sequence']}"
    token = service.ledger.begin(stream, attempt_id=attempt, owner_id=owner, expected_sequence=context["sequence"])
    case = context["cases"][context["cursor"]]
    root = service.directory / "streams" / stream
    store, refs, roles = EpisodeArtifacts(root), [], {}
    def save(role, value):
        ref = store.write_json(f"{stream}/{attempt}/{role}.json", value)
        refs.append(ref); roles[role] = ref["path"]
    boundary = {"case_id": case["case_id"], "attempt_id": attempt, "native": {}}
    save("initial", boundary)
    with store.trajectory(f"{stream}/{attempt}/trajectory.jsonl") as writer:
        writer.append({"step": 1, "after": {"success": True}})
        ref = writer.finish()
    refs.append(ref); roles["trajectory"] = ref["path"]
    save("final", {**boundary, "steps": 1, "success": True, "outcome": "success"})
    media = FakeMedia(root / stream / attempt, camera="camera", outer_run_id=owner).finish(not partial)
    media["manifest"]["path"] = str(Path(media["manifest"]["path"]).relative_to(root))
    refs.append(media["manifest"]); roles["media"] = media["manifest"]["path"]
    service.ledger.finish(token, outcome="success", steps=1, success=True,
                          metadata={"roles": roles, "media": media}, references=refs, key=attempt)
    return "rc-" + attempt, root / stream / attempt


def rw_attempt(service, stream, owner, monkeypatch):
    from local_platform.robotwin_execution import runner
    monkeypatch.setattr(runner, "EpisodeMedia", FakeMedia)
    execution = service._load(service.test.execution["id"])
    identity = next(item for item in execution["streams"] if item["stream_id"] == stream)
    runtime = json.loads(Path(identity["runtime_reference"]["path"]).read_text())
    class Task(Native):
        def __init__(self):
            super().__init__(success=True)
            self.identity = runtime
        def reset(self, *args):
            return {**super().reset(*args), "step_lim": runtime["step_lim"]}
        def step(self, action):
            return {**super().step(action), "take_action_cnt": runtime["step_lim"]}
    result = runner.run_candidate(service.ledger, stream, Task(), Policy(), service.directory / "streams" / stream,
                                  outer_run_id=owner)
    token = result["token"]
    return f"rw-{token['candidate_seed']}-{token['attempt']}", Path(result["result_reference"]["path"]).parent


@pytest.fixture(params=["robotwin", "robocasa"])
def native(request, monkeypatch):
    benchmark = request.param
    service = request.getfixturevalue(benchmark + "_service")
    setattr(service.manager, benchmark + "_execution", service)
    execution = service.create(service.test.payload)
    service.test.execution = execution
    stream = execution["streams"][0]["stream_id"]
    run = invocation(service, benchmark, execution, stream)
    other = invocation(service, benchmark, execution, stream)
    create = (lambda owner: rw_attempt(service, stream, owner, monkeypatch)) if benchmark == "robotwin" else (lambda owner: rc_attempt(service, stream, owner))
    app = FastAPI()
    mount_evaluation_media_api(app, service.manager)
    with TestClient(app) as client:
        yield service, benchmark, execution, stream, run, other, create, client


def test_paginated_cases_belong_only_to_this_run_and_video_supports_range(native):
    service, benchmark, execution, stream, run, other, create, client = native
    own, directory = create(run)
    foreign, _ = create(other)
    base = f"/api/runs/{run}/evaluation-media"
    index = client.get(base, params={"limit": 1}).json()
    assert index["scope"] == "run" and index["total"] == 1
    assert [item["id"] for item in index["items"]] == [own]
    assert client.get(base, params={"offset": 1}).json()["items"] == []
    assert client.get(base + "/cases/" + foreign).status_code == 404
    detail = client.get(base + "/cases/" + own).json()
    assert detail["availability"] == "available" and len(detail["videos"]) == 1
    video = client.get(detail["videos"][0]["url"], headers={"Range": "bytes=30-59"})
    assert video.status_code == 206 and video.content == bytes(range(30, 60))
    assert video.headers["content-type"] == "video/mp4" and "inline" in video.headers["content-disposition"]
    assert client.get(detail["images"][-1]["url"]).content == b"synthetic-jpeg-transport"
    assert client.get(base, params={"offset": 2**70}).status_code == 422
    assert client.get(base, params={"limit": 101}).status_code == 422


def test_exact_case_video_survives_outer_run_deletion(native, monkeypatch):
    service, benchmark, execution, stream, run, other, create, client = native
    own, _ = create(run)
    foreign, _ = create(other)
    base = f"/api/native-evaluation-media/{benchmark}/{execution['id']}/streams/{stream}/cases/"
    # The terminal run and its ordinary outputs are removable; the evaluation
    # ledger and candidate directory remain. A media read must not consult runs.
    with service.store.lock, service.store.db:
        service.store.db.execute("DELETE FROM runs WHERE id=?", (run,))
    def no_run_read(*args, **kwargs):
        pytest.fail("Case media must not require a deleted outer run")
    monkeypatch.setattr(service.store, "get", no_run_read)
    before = list(service.store.db.iterdump())
    response = client.get(base + own)
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["id"] == own and detail["availability"] == "available"
    assert detail["videos"][0]["url"] == base + own + "/videos/episode-0001.mp4"
    video = client.get(detail["videos"][0]["url"], headers={"Range": "bytes=30-59"})
    assert video.status_code == 206 and video.content == bytes(range(30, 60))
    assert client.get(detail["images"][-1]["url"]).content == b"synthetic-jpeg-transport"
    assert client.get(base + foreign).json()["id"] == foreign
    assert client.get(base + "unregistered").status_code == 404
    assert client.get(base + own + "/videos/unknown.mp4").status_code == 404
    assert client.get(base.replace(stream, "wrong-stream") + own).status_code == 404
    assert before == list(service.store.db.iterdump())


@pytest.mark.parametrize("damage", ["changed", "missing", "symlink"])
def test_direct_case_media_rejects_damaged_retained_video(native, damage, tmp_path):
    _, benchmark, execution, stream, run, _, create, client = native
    identifier, folder = create(run)
    file = folder / "episode-0001.mp4"
    file.unlink()
    if damage == "changed":
        file.write_bytes(bytes(reversed(range(256))))
    elif damage == "symlink":
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(bytes(range(256)))
        file.symlink_to(outside)
    base = f"/api/native-evaluation-media/{benchmark}/{execution['id']}/streams/{stream}/cases/{identifier}"
    result = client.get(base)
    assert result.status_code == 200 and result.json()["availability"] == "error"
    assert result.json()["videos"] == []
    assert client.get(base + "/videos/episode-0001.mp4").status_code == 409


@pytest.mark.parametrize("damage", ["changed", "missing", "symlink"])
def test_corrupt_video_is_an_explicit_error_without_eager_index_reads(native, damage, tmp_path):
    _, _, _, _, run, _, create, client = native
    identifier, folder = create(run)
    file = folder / "episode-0001.mp4"
    file.unlink()
    if damage == "changed":
        file.write_bytes(bytes(reversed(range(256))))
    elif damage == "symlink":
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(bytes(range(256)))
        file.symlink_to(outside)
    base = f"/api/runs/{run}/evaluation-media"
    assert client.get(base).json()["total"] == 1
    detail = client.get(base + "/cases/" + identifier).json()
    assert detail["availability"] == "error" and detail["videos"] == []
    assert client.get(base + f"/cases/{identifier}/videos/episode-0001.mp4").status_code == 409


def test_rw_legacy_scope_excludes_other_owned_runs_and_preserves_history(robotwin_service, monkeypatch):
    service = robotwin_service
    service.manager.robotwin_execution = service
    execution = service.create(service.test.payload); service.test.execution = execution
    stream = execution["streams"][0]["stream_id"]
    old = invocation(service, "robotwin", execution, stream)
    other = invocation(service, "robotwin", execution, stream)
    legacy, _ = rw_attempt(service, stream, None, monkeypatch)
    owned, _ = rw_attempt(service, stream, other, monkeypatch)
    app = FastAPI(); mount_evaluation_media_api(app, service.manager)
    before = list(service.store.db.iterdump())
    with TestClient(app) as client:
        result = client.get(f"/api/runs/{old}/evaluation-media").json()
        assert result["scope"] == "stream" and "不能归属于本次" in result["reason"]
        assert [case["id"] for case in result["items"]] == [legacy]
        assert client.get(f"/api/runs/{old}/evaluation-media/cases/{owned}").status_code == 404
        base = f"/api/native-evaluation-media/robotwin/{execution['id']}/streams/{stream}/cases/{legacy}"
        retained = client.get(base).json()
        assert retained["id"] == legacy and retained["scope"] == "stream"
        assert retained["attempt"] == 1 and retained["videos"] == []
        assert retained["images"] and "不能归属于本次" in retained["reason"]
        assert client.get(base + "/videos/episode-0001.mp4").status_code == 404
    assert before == list(service.store.db.iterdump())


def test_robocasa_partial_video_is_playable_and_not_marked_complete(robocasa_service):
    service = robocasa_service; service.manager.robocasa_execution = service
    execution = service.create(service.test.payload); stream = execution["streams"][0]["stream_id"]
    run = invocation(service, "robocasa", execution, stream)
    case, _ = rc_attempt(service, stream, run, partial=True)
    app = FastAPI(); mount_evaluation_media_api(app, service.manager)
    with TestClient(app) as client:
        detail = client.get(f"/api/runs/{run}/evaluation-media/cases/{case}").json()
        assert detail["availability"] == "available" and detail["videos"][0]["status"] == "interrupted"


def test_robocasa_4350_step_preview_uses_native_case_limits(robocasa_service, monkeypatch):
    service = robocasa_service; service.manager.robocasa_execution = service
    execution = service.create(service.test.payload); stream = execution["streams"][0]["stream_id"]
    run = invocation(service, "robocasa", execution, stream)
    monkeypatch.setattr(FakeMedia, "last_step", 4350)
    case, _ = rc_attempt(service, stream, run)
    app = FastAPI(); mount_evaluation_media_api(app, service.manager)
    with TestClient(app) as client:
        detail = client.get(f"/api/runs/{run}/evaluation-media/cases/{case}").json()
        assert detail["availability"] == "available"
        assert client.get(detail["images"][0]["url"]).content == b"synthetic-jpeg-transport"


def test_libero_existing_manifest_is_available_without_native_case_mapping(robocasa_service):
    service = robocasa_service
    run, _ = service.store.create({"benchmark_id": "libero", "source_kind": "protocol_cases", "task_id": "fixture",
                                  "capture_mode": "video", "episodes": 1, "max_steps": 40}, {}, None)
    service.store.update(run["id"], status="succeeded")
    FakeMedia(service.manager.directory / "runs" / run["id"], camera="camera", outer_run_id=run["id"]).finish(True)
    app = FastAPI(); mount_evaluation_media_api(app, service.manager)
    with TestClient(app) as client:
        base = f"/api/runs/{run['id']}/evaluation-media"
        index = client.get(base).json()
        assert index["scope"] == "run" and index["items"][0]["id"] == "episode-0001"
        detail = client.get(base + "/cases/episode-0001").json()
        assert detail["availability"] == "available" and detail["videos"][0]["name"] == "episode-0001.mp4"
