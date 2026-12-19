"""A migrated training export must not be copied into the API state directory."""

import errno
import fcntl
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import anyio
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.app.auth import mount_authentication
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.storage import ObjectVersionMissing
from local_platform.data_assets.dataset import MAX_JSON
from local_platform.generation_control import export_download
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation_control.records import GenerationRecords
from local_platform.native.content import canonical


@pytest.fixture
def published(tmp_path, monkeypatch):
    state, cache = tmp_path / "state", tmp_path / "cache"
    state.mkdir()
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(cache))
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", str(1024**2))
    monkeypatch.delenv("SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE", raising=False)
    identifier = "export-" + uuid4().hex
    url = "/api/dataset-exports/" + identifier
    data = b"PK" + b"0123456789" * 13200
    row = {"id": identifier, "dataset_id": "dataset-a", "format": "lerobot_v3", "extension": ".zip",
           "dataset_sha256": "b" * 64, "download_url": url, "size_bytes": len(data)}
    base = "generation/exports/" + identifier
    versions = {}
    bindings, manifests = {}, {}

    def publish(path, member, body):
        artifact = str(uuid4())
        checksum = sha256(body).hexdigest()
        version = uuid4().hex
        entry = {"path": member, "object_key": "internal/" + artifact, "version_id": version,
                 "size_bytes": len(body), "sha256": checksum}
        versions[(entry["object_key"], version)] = body
        bindings[path] = {"path": path, "artifact_id": artifact, "revision": 2,
                          "file_path": member, "sha256": checksum, "size_bytes": len(body)}
        manifests[artifact_ref("default", artifact, 2)] = {
            "project_id": "default", "artifact_id": artifact, "revision": 2, "files": [entry]}
        return entry

    payload = publish(base + ".zip", "content", data)
    index = publish(base + ".json", "content", canonical(row))
    store = Mock()

    def resolve(project, ref, *, candidate=None):
        assert candidate is None and project == "default"
        return manifests[ref]

    def confirm(key, version, size):
        if (key, version) not in versions:
            raise ObjectVersionMissing("internal storage key")
        if len(versions[key, version]) != size:
            raise ValueError("Version size differs")

    def exact(key, version, size, digest, *, output):
        confirm(key, version, size)
        raw = versions[key, version]
        output.write(raw)
        if digest != sha256(raw).hexdigest():
            raise ValueError("Bad digest")

    store.resolve.side_effect = resolve
    store.objects.exact.side_effect = exact
    store.objects.confirm_version.side_effect = confirm
    files = DomainFiles(store, state)
    monkeypatch.setattr(files, "lookup", lambda name: [bindings[name]] if name in bindings else [])
    monkeypatch.setattr(files, "hydrate", lambda *a, **k: pytest.fail("No hydration into API state"))
    service = SimpleNamespace(root=state / "generation", records=GenerationRecords(state / "generation"), domain_files=files)
    app = FastAPI()
    token = uuid4().hex
    mount_authentication(app, token)
    mount_generation_api(app, service)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        yield SimpleNamespace(
            state=state, cache=cache, store=store, service=service, client=client, url=url,
            identifier=identifier, base=base, row=row, index=index, data=data, payload=payload,
            publish=publish, versions=versions, bindings=bindings, manifests=manifests,
        )


def unlocked(cache):
    with next((cache / ".entries").glob("*/pin")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_migrated_export_keeps_authorization_range_version_and_cache_ownership(published):
    p = published
    assert p.client.get(p.url, headers={"Authorization": "invalid"}).status_code == 401
    assert p.client.get("/api/dataset-exports/" + p.identifier.upper()).status_code == 404
    p.store.resolve.assert_not_called()
    response = p.client.get(p.url)
    assert response.status_code == 200 and response.content == p.data
    assert response.headers["content-type"] == "application/zip"
    assert "dataset-a.lerobot_v3.zip" in response.headers["content-disposition"]
    etag = response.headers["etag"]
    assert etag == '"' + p.payload["sha256"] + '"'
    assert p.client.get(p.url, headers={"Range": "bytes=2-8", "If-Range": etag}).content == p.data[2:9]
    assert p.client.get(p.url, headers={"Range": "bytes=-10"}).content == p.data[-10:]
    assert p.client.get(p.url, headers={"Range": "bytes=1-", "If-Range": '"other"'}).content == p.data
    many = p.client.get(p.url, headers={"Range": "bytes=1-4,9-11"})
    assert many.status_code == 206 and p.data[1:5] in many.content and p.data[9:12] in many.content
    assert p.client.get(p.url, headers={"Range": "bytes=bad"}).status_code == 400
    assert p.client.get(p.url, headers={"Range": "bytes=900000-"}).status_code == 416
    unlocked(p.cache)
    assert sum(c.args[0] == p.payload["object_key"] for c in p.store.objects.exact.call_args_list) == 1
    assert not list(p.state.iterdir())
    del p.versions[p.payload["object_key"], p.payload["version_id"]]
    failed = p.client.get(p.url)
    assert failed.status_code == 409 and b"internal" not in failed.content
    unlocked(p.cache)


@pytest.mark.parametrize("format_", ["native_hdf5", "robomimic_hdf5", "lerobot_v3"])
def test_document_index_uses_bound_new_member_and_never_exposes_siblings(published, format_):
    p = published
    extension = ".zip" if format_ == "lerobot_v3" else ".hdf5"
    body = b"training export"
    p.publish(p.base + extension, "dataset" + extension, body)
    binding = p.bindings[p.base + extension]
    primary = p.manifests[artifact_ref("default", binding["artifact_id"], 2)]
    primary["files"].append(p.publish("generation/exports/other", "response.json", b"private"))
    document = {**p.row, "format": format_, "extension": extension, "size_bytes": len(body)}
    database = Mock()
    database.read.return_value = canonical(document)
    p.service.records.database = database
    p.bindings.pop(p.base + ".json")
    response = p.client.get(p.url + "?path=response.json")
    assert response.status_code == 200 and response.content == body
    assert response.headers["content-type"] == ("application/zip" if extension == ".zip" else "application/x-hdf5")
    database.read.assert_called_once_with("exports", p.identifier + ".json", MAX_JSON)
    assert not list(p.state.iterdir())
    unlocked(p.cache)


@pytest.mark.parametrize("case,status", [
    ("missing", 404), ("missing-binding", 404), ("wrong-length", 409), ("format", 409), ("id", 409),
    ("oversized-index", 413), ("payload", 409), ("binding", 409), ("unpublished", 409), ("capacity", 507),
    ("cross-project", 409), ("unsafe-name", 409), ("cache-corrupt", 409), ("unavailable", 503),
])
def test_export_fails_closed_even_with_local_copy(published, monkeypatch, case, status):
    p = published
    legacy = p.state / (p.base + ".zip")
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"unrelated")
    if case == "missing":
        del p.bindings[p.base + ".json"]
    elif case == "missing-binding":
        del p.bindings[p.base + ".zip"]
    elif case == "oversized-index":
        p.index["size_bytes"] = p.bindings[p.base + ".json"]["size_bytes"] = MAX_JSON + 1
    elif case == "payload":
        p.versions[p.payload["object_key"], p.payload["version_id"]] = b"x" * len(p.data)
    elif case == "binding":
        p.bindings[p.base + ".zip"]["sha256"] = "0" * 64
    elif case == "unpublished":
        p.manifests.clear()
    elif case == "capacity":
        monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", str(len(p.data)))
    elif case == "cross-project":
        next(iter(p.manifests.values()))["project_id"] = "other"
    elif case == "cache-corrupt":
        assert p.client.get(p.url).status_code == 200
        next(p.cache.glob("*/*/content")).write_bytes(b"x" * len(p.data))
    elif case == "unavailable":
        p.store.objects.confirm_version.side_effect = OSError(errno.EIO, "private path")
    else:
        patch = {"wrong-length": {"size_bytes": 1}, "id": {"id": "another"}, "format": {"extension": ".hdf5"},
                 "unsafe-name": {"dataset_id": "../path"}}[case]
        p.publish(p.base + ".json", "content", canonical({**p.row, **patch}))
    response = p.client.get(p.url)
    assert response.status_code == status and b"private path" not in response.content
    assert legacy.read_bytes() == b"unrelated"
    if case == "oversized-index":
        p.store.objects.exact.assert_not_called()
    if case not in ("cache-corrupt", "payload"):
        assert all(c.args[0] != p.payload["object_key"] for c in p.store.objects.exact.call_args_list)


@pytest.mark.parametrize("interrupted", ["constructor", "before", "during", "cancel"])
def test_interruption_always_releases_cache_pin(published, monkeypatch, interrupted):
    p = published
    if interrupted == "constructor":
        def broken(*args, **kwargs):
            raise RuntimeError("failed")
        monkeypatch.setattr(export_download, "CachedExportResponse", broken)
        with pytest.raises(RuntimeError, match="failed"):
            export_download.export_response(p.service, p.identifier)
    else:
        response = export_download.export_response(p.service, p.identifier)
        with pytest.raises(BlockingIOError):
            unlocked(p.cache)

        async def request():
            async def send(event):
                if interrupted == "cancel":
                    scope.cancel()
                    await anyio.sleep(0)
                if interrupted == "before" or event["type"] == "http.response.body":
                    raise ConnectionError("disconnected")
            with anyio.CancelScope() as scope:
                await response({"method": "GET", "type": "http", "headers": []}, None, send)

        if interrupted == "cancel":
            anyio.run(request)
        else:
            with pytest.raises(ConnectionError, match="disconnected"):
                anyio.run(request)
        assert response.handle.closed
    unlocked(p.cache)
