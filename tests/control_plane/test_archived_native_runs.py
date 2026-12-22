"""SQLite capture to a fresh history reader, without restoring process ownership."""
from contextlib import closing
import json
from shutil import copyfile
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.evaluation_protocols import digest
from local_platform.migration import snapshot
from local_platform.migration.files import object_path
from local_platform.migration.materialize import check_hydrated_files, materialize
from local_platform.native.execution_service import NativeExecutionService
from local_platform.native.live_progress import EpisodeProgress
from local_platform.runs.api import mount_run_queries
from local_platform.runs.live_episodes import ARCHIVE, live_progress, live_video
from local_platform.runs.repository import Store
from tests.control_plane.test_live_native_runs import VIDEO, attempt, native_records


def record(source, run, *, stream="stream", definition=None):
    class Service(NativeExecutionService):
        namespace = run["source_kind"].removesuffix("_native")
        source = run["source_kind"]

    store = Store(source)
    with closing(store.db) as db, db:
        Service(SimpleNamespace(store=store), None)
        if definition is not None:
            db.execute(f"INSERT INTO {Service.namespace}_executions VALUES(?,?,?,?)",
                       (definition["id"], "date", json.dumps(definition), digest(definition)))
        db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], run["status"], "date", json.dumps(run)))
        db.execute(f"INSERT INTO {Service.namespace}_stream_runs VALUES(?,?,?,?,?,NULL,0)",
                   (run["id"], "execution", stream, "date", run["status"]))


def cancelled_history(source, clip):
    run, native, _ = attempt(source, "libero")
    definition = {"id": "execution", "streams": [{"stream_id": "stream"}]}
    run.update(benchmark_id="libero", status="cancelled",
               execution_binding={"libero_definition_sha256": digest(definition)})
    video = native / "chosen.mp4"
    video.write_bytes(clip)
    EpisodeProgress(native).completed("sample", 0, False, video=video, camera="agentview")
    (native / "unpublished.mp4").write_bytes(VIDEO)
    record(source, run, definition=definition)
    return run["id"]


def check_cancelled_history(api, reader, run_id, clip):
    native = reader / "runs" / run_id / "native"
    row, = api.get("/api/runs", params={"query": run_id}).json()["items"]
    detail = api.get("/api/runs/" + run_id).json()
    assert row["completed_episodes"] == detail["completed_episodes"] == 1
    assert row["status"] == detail["status"] == "cancelled" and not detail.get("result")
    episode, = detail["native_episodes"]
    assert episode["success"] is False
    assert {p.name for p in native.iterdir()} == {ARCHIVE}
    response = api.get(episode["video_url"], headers={"Range": "bytes=17-63"})
    assert response.status_code == 206 and response.content == clip[17:64]
    assert response.headers["content-range"] == f"bytes 17-63/{len(clip)}"
    assert {p.name for p in native.iterdir()} == {ARCHIVE, "chosen.mp4"}
    assert (native / "chosen.mp4").read_bytes() == clip


def history(root, run, files=None):
    store = SimpleNamespace(get=lambda _: run, page=lambda *_: {"items": [run]})
    app = FastAPI()
    mount_run_queries(app, lambda: store, root, domain_files=files)
    return TestClient(app)


def cold_files(vault, root, records, reads):
    def exact(key, version, size, checksum, *, output):
        reads.append(key)
        assert version == "sealed" and records[key]["sha256"] == checksum
        data = object_path(vault, checksum).read_bytes()
        assert len(data) == size
        output.write(data)

    class Files(DomainFiles):
        def lookup(self, name, *, tree=False):
            assert not tree
            item = records.get(name)
            return [{"path": name, "sha256": item["sha256"], "size_bytes": item["bytes"]}] if item else []

        def member_reader(self):
            return lambda row: (None, None, {**row, "version_id": "sealed", "object_key": row["path"]})

    return Files(SimpleNamespace(objects=SimpleNamespace(exact=exact)), root)


@pytest.mark.parametrize("mode", ["libero", "simpler", "robotwin_serial", "ppo", "visual", "dojo"])
def test_interrupted_native_history_after_capture(tmp_path, mode):
    source, vault, restored = tmp_path / "source", tmp_path / "vault", tmp_path / "files"
    family = {"ppo": "maniskill", "visual": "maniskill", "dojo": "robodojo"}.get(mode, mode)
    run, native, before = attempt(source, family)
    run.update(status="cancelled" if family == mode else "failed", execution_binding={"definition": "original"})
    if family == mode:
        video = native / "episode.mp4"
        video.write_bytes(VIDEO)
        EpisodeProgress(native).completed("sample", 0, False, video=video, camera="agentview")
        with (native / "live-episodes.jsonl").open("ab") as log:
            log.write(b"partial")
    else:
        dest, names = native_records(run, native, mode)
        video = dest / names[0]
    record(source, run)
    path = "/api/runs/" + run["id"]
    expected = before.get(path).json()
    assert expected["completed_episodes"] == 1
    url = expected["native_episodes"][0]["video_url"]
    manifest = snapshot.capture(source, vault)
    assert not (native / ARCHIVE).exists()
    records = {row["path"]: row for row in manifest["files"]}
    materialize(vault, restored)
    check_hydrated_files(restored, manifest, [(k, v["sha256"], v["bytes"]) for k, v in records.items()])
    local = history(restored, run)
    assert local.get(path).json() == expected and "result" not in run
    assert local.get(url).content == VIDEO
    (restored / video.relative_to(source)).write_bytes(b"x" * len(VIDEO))
    assert local.get(url).status_code == 404

    reads = []
    files = cold_files(vault, tmp_path / "cold", records, reads)
    remote = history(files.root, run, files)
    assert remote.get("/api/runs").json()["items"][0]["completed_episodes"] == 1
    assert remote.get(path).json() == expected
    index = (native / ARCHIVE).relative_to(source).as_posix()
    assert reads == [index]
    response = remote.get(url, headers={"Range": "bytes=0-7"})
    clip = video.relative_to(source).as_posix()
    assert response.status_code == 206 and response.content == VIDEO[:8]
    assert reads == [index, clip]
    del records[clip]
    assert remote.get(url).status_code == 404
    del records[index]
    assert remote.get(path).json()["completed_episodes"] == 0 and remote.get(url).status_code == 404
    run["execution_binding"]["definition"] = "changed"
    assert local.get(path).json()["completed_episodes"] == 0 and local.get(url).status_code == 404


@pytest.mark.parametrize("fault", ["ledger", "registry", "published", "missing", "stale_clip", "hardlink", "bad_tail"])
def test_capture_preserves_only_owned_evidence(tmp_path, fault):
    source, vault, restored = tmp_path / "source", tmp_path / "vault", tmp_path / "files"
    run, native, _ = attempt(source, "libero")
    run.update(status="failed")
    video = native / "episode.mp4"
    video.write_bytes(VIDEO)
    EpisodeProgress(native).completed("sample", 0, True, video=video, camera="agentview")
    if fault == "published":
        run["result"] = {"cases": [{"case_id": "frozen"}]}
    if fault == "stale_clip":
        video.write_bytes(b"x" * len(VIDEO))
    if fault == "hardlink":
        (tmp_path / "other.mp4").hardlink_to(video)
    if fault == "bad_tail":
        with (native / "live-episodes.jsonl").open("ab") as log:
            log.write(b"bad\n")
    owner = native / "processes.json"
    registry = json.loads(owner.read_bytes())
    if fault == "registry":
        registry["context"]["stream_id"] = "another"
    registry.update(worker_identity={"pid": 98765}, local="/private/path")
    receipt = "processes.json." + "a" * 32 + ".cleanup.json"
    for filename in ("processes.json", "policy-processes.json", receipt, receipt + ".worker.json",
                     "policy-ready.json", "policy-ready.tmp", "policy-processes.json.98765.tmp"):
        (native / filename).write_text(json.dumps(registry))
    if fault == "missing":
        owner.unlink()
    record(source, run, stream="another" if fault == "ledger" else "stream")
    manifest = snapshot.capture(source, vault)
    names = {row["path"].split("/")[-1] for row in manifest["files"]}
    assert names - {ARCHIVE} == {"episode.mp4", "live-episodes.jsonl"}
    assert (native / "policy-processes.json").is_file()
    if fault not in {"stale_clip", "hardlink", "bad_tail"}:
        assert ARCHIVE not in names
        return
    materialize(vault, restored)
    index = restored / native.relative_to(source) / ARCHIVE
    assert "98765" not in index.read_text() and "/private" not in index.read_text()
    detail = live_progress(restored / "runs", run, detail=True)
    assert detail["completed_episodes"] == 1
    if fault == "bad_tail":
        assert detail["progress_error"]
    else:
        assert detail["native_episodes"][0]["video_url"] is None


def test_archive_requires_stable_registry_until_publication(tmp_path, monkeypatch):
    source, vault = tmp_path / "source", tmp_path / "vault"
    run, native, _ = attempt(source, "libero")
    run.update(status="cancelled")
    EpisodeProgress(native).completed("sample", 0, True)
    record(source, run)
    verify = snapshot.verify_frozen_state

    def replace(*args):
        result = verify(*args)
        (native / "processes.json").write_text("{}")
        return result

    monkeypatch.setattr(snapshot, "verify_frozen_state", replace)
    with pytest.raises(ValueError, match="changed before publication"):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists()


def test_reverse_transfer_retains_archive_without_new_process_evidence(tmp_path):
    from local_platform.migration.reverse import _stage_artifacts

    source, vault, restored = tmp_path / "source", tmp_path / "vault", tmp_path / "files"
    run, native, _ = attempt(source, "libero")
    run.update(status="cancelled")
    video = native / "clip.mp4"
    video.write_bytes(VIDEO)
    EpisodeProgress(native).completed("sample", 0, True, video=video, camera="agentview")
    record(source, run)
    manifest = snapshot.capture(source, vault)
    materialize(vault, restored)
    retained = {r["path"]: (r["sha256"], r["bytes"]) for r in manifest["files"]}
    legacy = tmp_path / "reversed"
    legacy.mkdir()
    _stage_artifacts(restored, legacy, retained, set())
    copyfile(vault / "databases/runs.sqlite3", legacy / "platform.sqlite3")
    assert not (legacy / native.relative_to(source) / "processes.json").exists()
    assert live_progress(legacy / "runs", run, detail=False) == {"completed_episodes": 1}
    assert snapshot.capture(legacy, tmp_path / "second")["files"] == manifest["files"]
    target = restored / native.relative_to(source) / ARCHIVE
    target.write_text(target.read_text().replace('"success":true', '"success":false'))
    assert live_progress(restored / "runs", run, detail=True)["completed_episodes"] == 0
    with pytest.raises(ValueError):
        live_video(restored / "runs", run, 0, "agentview")
