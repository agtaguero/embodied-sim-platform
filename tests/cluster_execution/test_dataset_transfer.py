"""Offline import publication and HTTP reads on a different, initially empty API root.

Use the worker handlers and exact-version reader, with in-memory substitutes
for the object transport, task ledger and PG domain bindings.
"""

from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
import errno
from hashlib import sha256
from io import BufferedReader, BytesIO
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.cluster_execution import runner
from local_platform.cluster_execution.artifact_store import transfers
from local_platform.cluster_execution.artifact_store.bundles import freeze_inputs, validate_bundle
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.materialize import StreamInput
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
from local_platform.cluster_execution.artifact_store.storage import (
    MIB, ObjectVersionMissing, S3Versions, file_plan, version_identity,
)
from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
from local_platform.cluster_execution.models import document_digest
from local_platform.data_assets.dataset import export_dataset
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.generation_control import download_sources
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation_control.import_requests import DatasetImports
from local_platform.generation_control.preview import mount_preview_api
from local_platform.generation_control.service import GenerationService
from local_platform.native.content import canonical, digest, file_digest
from .cpu_dataset_transfer import check_download, check_frame, sample_dataset, worker


def cpu_profile():
    return SimpleNamespace(id="cpu-data", image="example/worker-data@sha256:" + "a" * 64, sha256="b" * 64,
                           resources=SimpleNamespace(ephemeral_storage_mib=8192),
                           handlers=("cli.dataset_transfer", "dataset.import_inspected", "dataset.inspect", "dataset.preview"))


def import_attempt(profile, run_id, handler, invocation, result):
    envelope = dict(handler=handler, payload={"schema": OBJECT_SCHEMA, "invocation": invocation},
                    profile_id=profile.id, profile_sha256=profile.sha256, image_digest=profile.image)
    return dict(scope="dataset_import", run_id=run_id, state="succeeded", cleanup_complete=True,
                envelope=envelope, attempt_id="attempt-1", fencing_token=1, result_sha256=document_digest(result))


class OfflineVersions(S3Versions):
    """Only replace SDK I/O. Production code checks returned version, size and SHA."""

    def __init__(self):
        self.bodies = {}
        self.reads = []
        self.client = SimpleNamespace(head_object="HEAD", get_object="GET")

    def _version_errors(self):
        return nullcontext()

    def _version_response(self, operation, key, version):
        raw = self.bodies.get((key, version_identity(version)))
        if raw is None:
            raise ObjectVersionMissing("No such version")
        response = {"VersionId": version, "ContentLength": len(raw)}
        if operation == "GET":
            self.reads.append((key, version))
            response["Body"] = BytesIO(raw)
        return response

    def seal(self, folder, manifest):
        rows = []
        for row in manifest["files"]:
            name = row["path"]
            self.bodies[name, "published"] = (folder / name).read_bytes()
            self.bodies[name, "latest"] = b"x" * row["size_bytes"]
            rows.append(dict(row, object_key=name, version_id="published"))
        return rows


class OfflineInputs:
    """In-memory sessions behind real bundle freezing, transfer and admission."""

    db = None
    max_bytes = 16 * 1024**3

    def __init__(self):
        self.objects = SimpleNamespace(ticket=lambda operation, key, ttl, **kwargs: key)
        self.keys = []
        self.data = {}
        self.committed = False

    def open_upload(self, project, actor, key, files, **kwargs):
        assert actor == "input-staging" and key.startswith("inputs:")
        if self.keys:
            assert key == self.keys[0]
        self.keys.append(key)
        self.plan = {item["path"]: item for item in file_plan(files, self.max_bytes)}
        return {"upload_id": "test", "ref": key, "state": "COMMITTED" if self.committed else "OPEN"}

    def file(self, upload, project, actor, path, **kwargs):
        return dict(self.plan[path], object_key=path, part_size=8 * MIB,
                    version_id="frozen" if path in self.data else None), 1

    def send(self, path, data):
        assert path not in self.data
        self.data[path] = data
        return {"version_id": "frozen"}

    def confirm(self, upload, project, actor, path, version, **kwargs):
        assert version == "frozen" and sha256(self.data[path]).hexdigest() == self.plan[path]["sha256"]

    def seal(self, upload, project, actor):
        assert self.data.keys() == self.plan.keys()
        self.committed = True
        return {"ref": self.keys[-1]}

    def resolve(self, project, ref):
        assert self.committed and ref == self.keys[-1]
        files = list(self.plan.values())
        return {"sha256": document_digest(files), "files": files}


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    root = tmp_path_factory.mktemp("cpu-import")
    profile = cpu_profile()
    cluster = SimpleNamespace(profile_for=lambda *args, **kwargs: profile)
    objects = OfflineVersions()
    store = SimpleNamespace(objects=objects)
    files = DomainFiles(store, root / "controller")
    service = GenerationService(SimpleNamespace(directory=files.root, domain_files=files, cluster_execution=cluster), list)
    assets = PublishedDatasetAssets(SimpleNamespace(), service)
    # The database queue is covered by test_postgres_dataset_imports. Carry
    # the actual uploaded bytes across that boundary, through a temporary file.
    archive, frozen = root / "upload.zip", root / "frozen.zip"
    export_dataset(sample_dataset(root), archive)

    def enqueue(path, key):
        request_id = "import-" + sha256(key.encode()).hexdigest()
        frozen.write_bytes(path.read_bytes())
        return {"id": request_id, "status": "QUEUED", "status_url": "/api/dataset-imports/" + request_id}

    service.import_requests = SimpleNamespace(submit=enqueue)
    app = FastAPI()
    mount_generation_api(app, service)
    with TestClient(app) as client:
        upload = client.post("/api/datasets/import", content=archive.read_bytes(),
                             headers={"Content-Type": "application/zip", "Prefer": "respond-async", "Idempotency-Key": "sample"})
    assert upload.status_code == 202 and not list((service.root / "uploads").iterdir())
    request_id = upload.json()["id"]
    _, handler, invocation = service.import_worker_request(request_id, include_preview=True)
    assert handler == "dataset.import_inspected"
    output, result, sealed = worker(root / "import", handler, invocation, {"archive.zip": frozen})
    artifact = str(uuid4())
    ref = artifact_ref("default", artifact, 1)
    rows = objects.seal(output, sealed)
    revision = {"project_id": "default", "artifact_id": artifact, "revision": 1, "files": rows}
    store.resolve = lambda project, target: {("default", ref): revision}[project, target]
    bindings = {}

    def bind(path, target, member, checksum):
        assert target == ref
        entry = next(row for row in rows if row["path"] == member)
        assert checksum == entry["sha256"]
        name = files.name(path)
        bindings[name] = dict(path=name, artifact_id=artifact, revision=1, file_path=member,
                              size_bytes=entry["size_bytes"], sha256=checksum)

    files.bind = bind
    files.lookup = lambda name, tree=False: [row for path, row in bindings.items()
                                            if path == name or tree and path.startswith(name + "/")]
    attempt = import_attempt(profile, request_id, handler, invocation, result)
    attempt["result"] = {"artifact_ref": ref}
    ledger = SimpleNamespace(get=lambda _: attempt, latest_for_run=lambda *_: attempt, lock=service.lock, db=Mock())
    remote = SimpleNamespace(executor=SimpleNamespace(store=ledger, artifacts=SimpleNamespace(domain_files=files)),
                             configuration=SimpleNamespace())
    verified = runner.VerifiedRemoteResult(runner.RemoteHandle(remote, attempt), attempt, result, None, sealed,
                                           _objects=SealedFiles(objects, rows))
    remote.verify = lambda *_: verified

    def register(manifest, *, receipt):
        assets._read_inspection(verified, "data/inspection.json", manifest["id"], manifest["sha256"], receipt)
        return receipt

    assets.ensure_published = register
    assets.reserve_families = Mock()
    imports = SimpleNamespace(store=ledger, runner=remote, service=service)
    DatasetImports._publish(imports, {"current_attempt_id": attempt["attempt_id"], "task_id": "task-1",
                                      "archive_sha256": file_digest(archive)})
    dataset_id, preview, warning, _ = ledger.db.execute.call_args.args[1]
    manifest = result["value"]["manifest"]
    assert dataset_id == manifest["id"] and warning is None and len(bindings) == 5
    assert manifest["native_success_verified"] is False
    assert preview.obj["attempt_id"] == attempt["attempt_id"]
    return SimpleNamespace(manifest=manifest, cluster=cluster, bodies=objects.bodies, resolve=store.resolve,
                           lookup=files.lookup, preview=preview.obj)


@pytest.fixture
def cold_api(tmp_path, published, monkeypatch):
    objects = OfflineVersions()
    objects.bodies.update(published.bodies)
    frozen = OfflineInputs()
    monkeypatch.setattr(transfers, "send_part", frozen.send)
    files = DomainFiles(SimpleNamespace(objects=objects, resolve=published.resolve, max_bytes=frozen.max_bytes),
                        tmp_path / "empty-api")
    files.lookup = published.lookup
    service = GenerationService(SimpleNamespace(directory=files.root, domain_files=files,
                                                cluster_execution=published.cluster), list)
    service.import_requests = SimpleNamespace(preview=lambda _: published.preview)
    service.records.database = SimpleNamespace(dataset_access=Mock(side_effect=lambda *a, **kw: nullcontext()))
    app = FastAPI()
    mount_generation_api(app, service)
    mount_preview_api(app, service)
    calls = []
    staged = []

    def run(scope, identifier, handler, invocation, *, inputs, route, **kwargs):
        assert scope == route
        if scope == "dataset_preview":
            assert handler == "dataset.preview" and invocation["episode_id"] == "candidate-000001"
            assert set(inputs) == {"dataset/manifest.json", "dataset/episodes/candidate-000001.json",
                                   "dataset/episodes/candidate-000001.npz"}
        else:
            assert handler == {"dataset_download": "cli.dataset_transfer", "dataset_export": "cli.dataset_export"}[scope]
            staged.append(dict(inputs))
            if service.domain_files is not None:
                storage = cpu_profile().resources.ephemeral_storage_mib
                payload = freeze_inputs(frozen, inputs, invocation, storage_mib=storage)
                assert validate_bundle(frozen, payload, storage) == payload
                inputs = {name: frozen.data["files/" + name] for name in inputs}
        calls.append(scope)
        output, result, sealed = worker(tmp_path / identifier, handler, invocation, inputs)
        handle = Mock(spec=runner.RemoteHandle)
        handle.ownership_guard.side_effect = nullcontext
        if service.domain_files is None:
            return runner.VerifiedRemoteResult(handle, {}, result, output, sealed)
        rows = objects.seal(output, sealed)
        return runner.VerifiedRemoteResult(handle, {}, result, None, sealed, _objects=SealedFiles(objects, rows))

    monkeypatch.setattr(runner, "RemoteWorkerRunner", lambda _: SimpleNamespace(run=run))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, service=service, objects=objects, calls=calls, staged=staged, frozen=frozen,
                              base="/api/datasets/" + published.manifest["id"], run=run)


@pytest.mark.parametrize("fault", ["missing-member", "missing-version", "different-binding", "offline"])
def test_warm_inspection_cannot_hide_lost_published_files(cold_api, published, monkeypatch, fault):
    from local_platform.data_assets.dataset_inspection import inspect_dataset
    from local_platform.execution_errors import VersionReadUnavailable

    service = cold_api.service
    domain = service.domain_files
    objects = domain.store.objects
    assets = PublishedDatasetAssets(SimpleNamespace(), service)
    dataset_id = published.manifest["id"]
    checksum = published.manifest["sha256"]
    directory = service.dataset_directory(dataset_id)
    inspection = inspect_dataset(directory, dataset_id, checksum)
    objects.reads.clear()
    confirmations = Mock(wraps=objects.confirm_version)
    monkeypatch.setattr(objects, "confirm_version", confirmations)
    assets._verify_inspected_files(dataset_id, checksum, inspection)
    assert not objects.reads
    files = inspection[1]
    name = next(row["path"] for row in files if row["format"] == "npz")
    path = directory / name
    snapshot = path.read_bytes()
    lookup = domain.lookup
    row, = lookup(domain.name(path))
    member = domain._entry(row)
    error = ValueError
    if fault == "missing-member":
        monkeypatch.setattr(domain, "lookup",
                            lambda *a, **kw: [r for r in lookup(*a, **kw) if r["path"] != row["path"]])
    elif fault == "missing-version":
        del objects.bodies[member["object_key"], member["version_id"]]
        error = ObjectVersionMissing
    elif fault == "different-binding":
        replacement = next(r for r in lookup(domain.name(directory), tree=True)
                           if r["path"].endswith(".npz") and r != row)

        def changed(*args, **kwargs):
            return [dict(replacement, path=row["path"]) if r == row else r for r in lookup(*args, **kwargs)]

        monkeypatch.setattr(domain, "lookup", changed)
    else:
        confirmations.side_effect = VersionReadUnavailable("temporary")
        error = VersionReadUnavailable
    with pytest.raises(error):
        assets._verify_inspected_files(dataset_id, checksum, inspection)
    assert not objects.reads and path.read_bytes() == snapshot
    assert confirmations.call_count >= len(files)


@pytest.fixture
def export_api(cold_api, monkeypatch):
    """Retain the CPU export handler, separate its real route from the data worker."""
    api = cold_api
    profile = SimpleNamespace(resources=SimpleNamespace(ephemeral_storage_mib=32))
    selected = Mock(return_value=profile)
    api.service.manager.cluster_execution = SimpleNamespace(profile_for=selected)
    api.service.manager.compute_lock = object()
    api.service.records.write = Mock()
    api.service.domain_files.store.resolve = Mock(wraps=api.service.domain_files.store.resolve)
    api.selected = selected
    api.active = []

    @contextmanager
    def access(name, *, exclusive):
        assert not exclusive
        api.active.append(name)
        try:
            yield
        finally:
            assert api.active.pop() == name

    def lease(_, scope, export_id, *, cancel):
        def run(handler, invocation, **kwargs):
            assert api.active and scope == "dataset_export" and cancel is api.service.stop
            return api.run(scope, export_id, handler, invocation, route=scope, **kwargs)
        return nullcontext(SimpleNamespace(remote=True, run=run, assert_current=Mock()))

    monkeypatch.setattr(api.service.records.database, "dataset_access", access)
    monkeypatch.setattr("local_platform.generation.exports.cpu_lease", lease)
    return api


def test_training_export_uses_one_read_per_retained_input_without_localizing_arrays(export_api, published):
    import h5py

    api = export_api
    dataset = published.manifest["id"]
    result = api.service.export_training_dataset(dataset, {"format": "native_hdf5"})
    assert result["dataset_sha256"] == published.manifest["sha256"]
    archive = api.service.root / "exports" / (result["id"] + ".hdf5")
    with h5py.File(archive) as f:
        assert json.loads(f.attrs["manifest_json"]) == published.manifest
        assert f["data"].attrs["total"] == 4
        for n, green in enumerate((120, 210)):
            assert f[f"data/demo_{n}/obs__rgb"][1, 0, 0, 1] == green
    assert api.service.records.write.call_args.args[1] == result
    api.selected.assert_called_once_with("cli.dataset_export", route="dataset_export")
    inputs, = api.staged
    assert len(inputs) == 5 and all(isinstance(source, StreamInput) for source in inputs.values())
    assert api.service.domain_files.store.resolve.call_count == 1
    assert sorted(api.objects.reads) == sorted((name, "published") for name in (
        *(f"data/datasets/{dataset}/{p.removeprefix('dataset/')}" for p in inputs),
        "response.json", "dataset.hdf5"))
    assert not api.active and not list(api.service.datasets.iterdir())


@pytest.mark.parametrize("fault", ["missing", "changed", "cancelled", "rebound"])
def test_training_export_fences_lost_inputs_and_late_changes(export_api, published, fault, monkeypatch):
    api = export_api
    dataset = published.manifest["id"]
    key = f"data/datasets/{dataset}/episodes/candidate-000001.npz"
    if fault in {"missing", "changed"}:
        stale = api.service.datasets / dataset / "episodes" / "candidate-000001.npz"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(api.objects.bodies[key, "published"])
        if fault == "missing":
            del api.objects.bodies[key, "published"]
        else:
            api.objects.bodies[key, "published"] = api.objects.bodies[key, "latest"]
    elif fault == "cancelled":
        api.service.stop.set()
    else:
        def rebound(name, tree=False):
            original = published.lookup(name, tree)
            return [dict(r, revision=2) for r in original] if api.calls else original
        monkeypatch.setattr(api.service.domain_files, "lookup", rebound)
    with pytest.raises((HTTPException, ObjectVersionMissing)) as error:
        api.service.export_training_dataset(dataset, {"format": "native_hdf5"})
    if isinstance(error.value, HTTPException):
        assert error.value.status_code == (503 if fault == "cancelled" else 409)
    assert api.calls == (["dataset_export"] if fault == "rebound" else [])
    assert not api.active and not list((api.service.root / "exports").glob("*.hdf5"))
    api.service.records.write.assert_not_called()


def test_training_export_checks_its_own_input_budget_before_array_reads(export_api, published):
    api = export_api
    api.selected.return_value.resources.ephemeral_storage_mib = 0
    with pytest.raises(HTTPException) as error:
        api.service.export_training_dataset(published.manifest["id"], {"format": "lerobot_v3"})
    assert error.value.status_code == 413 and not api.active
    assert not any(key.endswith(".npz") for key, _ in api.objects.reads)
    assert not api.calls
    api.service.records.write.assert_not_called()


def test_cpu_transfer_after_api_restart(cold_api, published, tmp_path):
    api = cold_api
    for number, green in enumerate((120, 210)):
        episode = f"{api.base}/episodes/candidate-{number:06d}"
        assert api.client.get(episode).json()["frames"] == 3
        frame = api.client.get(episode + "/frame", params={"index": 1, "field": "obs__rgb"})
        check_frame(frame.content, green)
        assert api.calls == ["dataset_preview"] * (number * 2)
    assert not list(api.service.datasets.iterdir())
    response = api.client.get(api.base + "/download")
    assert response.status_code == 200 and api.calls[-1] == "dataset_download"
    archive = tmp_path / "download.zip"
    archive.write_bytes(response.content)
    assert response.headers["etag"] == '"' + file_digest(archive) + '"'
    assert int(response.headers["content-length"]) == archive.stat().st_size
    check_download(archive, tmp_path / "reopened", published.manifest)
    assert ("dataset.zip", "published") in api.objects.reads
    assert {version for _, version in api.objects.reads} == {"published"}
    api.service.records.database.dataset_access.assert_called_once_with(published.manifest["id"], exclusive=False)
    assert not list(api.service.datasets.iterdir())
    assert all(isinstance(source, StreamInput) for source in api.staged[0].values())


def test_download_uses_only_declared_inputs_and_preserves_existing_files(cold_api, published):
    api = cold_api
    dataset = published.manifest["id"]
    directory = api.service.datasets / dataset
    directory.mkdir()
    stale = directory / "manifest.json"
    stale.write_bytes(b"old bytes")
    unrelated = directory / "local-note"
    unrelated.write_bytes(b"not a worker input")
    name = f"datasets/{dataset}/manifest.json"
    extra = dict(published.lookup(name)[0], path=f"datasets/{dataset}/other.json")
    api.service.domain_files.lookup = lambda name, tree=False: published.lookup(name, tree) + ([extra] if tree else [])
    store = api.service.domain_files.store
    store.resolve = Mock(wraps=store.resolve)
    response = api.client.get(api.base + "/download")
    assert response.status_code == 200
    inputs, = api.staged
    assert set(inputs) == {"dataset/manifest.json", *(f"dataset/episodes/candidate-{n:06d}.{ext}"
                          for n in range(2) for ext in ("json", "npz"))}
    assert all(isinstance(source, StreamInput) for source in inputs.values())
    assert store.resolve.call_count == 1
    assert len(api.objects.reads) == len(inputs) + 1  # The response ZIP is also versioned.
    assert sorted(p.name for p in directory.iterdir()) == ["local-note", "manifest.json"]
    assert stale.read_bytes() == b"old bytes" and unrelated.read_bytes() == b"not a worker input"


def test_download_accepts_single_member_revisions_at_their_own_version(cold_api, published, tmp_path):
    api = cold_api
    files = api.service.domain_files
    dataset = published.manifest["id"]
    name = f"datasets/{dataset}/episodes/candidate-000001.npz"
    row, = published.lookup(name)
    artifact = str(uuid4())
    previous = dict(row, file_path="content", artifact_id=artifact, revision=7)
    member = {"path": "content", "object_key": "historical/episode", "version_id": "v7",
              "size_bytes": row["size_bytes"], "sha256": row["sha256"]}
    ref = artifact_ref("default", artifact, 7)
    revision = {"project_id": "default", "artifact_id": artifact, "revision": 7, "files": [member]}
    files.lookup = lambda path, tree=False: [previous if entry == row else entry for entry in published.lookup(path, tree)]
    files.store.resolve = lambda project, target: revision if target == ref else published.resolve(project, target)
    version = member["object_key"], member["version_id"]
    api.objects.bodies[version] = api.objects.bodies.pop((row["file_path"], "published"))
    response = api.client.get(api.base + "/download")
    assert response.status_code == 200 and api.objects.reads.count(version) == 1
    archive = tmp_path / "mixed.zip"
    archive.write_bytes(response.content)
    check_download(archive, tmp_path / "reopened", published.manifest)


def test_warm_copy_cannot_mask_lost_retained_version(cold_api, published):
    api = cold_api
    dataset = published.manifest["id"]
    directory = api.service.dataset_directory(dataset)
    array = "episodes/candidate-000001.npz"
    original = api.objects.bodies.pop((f"data/datasets/{dataset}/{array}", "published"))
    assert api.client.get(api.base + "/download").status_code == 409
    assert not api.calls and (directory / array).read_bytes() == original


def test_download_matches_existing_frozen_tree_without_keeping_all_indexes(cold_api, published, monkeypatch):
    api = cold_api
    directory = api.service.dataset_directory(published.manifest["id"])
    paths = runner.stage_tree(directory, "dataset")
    original = freeze_inputs(api.frozen, paths, {}, storage_mib=8192)
    assert original["artifact_ref"] == api.frozen.keys[0]
    api.objects.reads.clear()
    # Every index fits individually. The joint size exceeds the inline budget.
    limit = max(path.stat().st_size for path in paths.values() if path.suffix == ".json")
    monkeypatch.setattr(download_sources, "MAX_JSON", limit)
    assert api.client.get(api.base + "/download").status_code == 200
    assert api.frozen.keys == [original["artifact_ref"]] * 2
    assert len([key for key, _ in api.objects.reads if key.endswith(".json")]) > 3
    assert len([key for key, _ in api.objects.reads if key.endswith(".npz")]) == 2


def test_cancel_mid_upload_closes_the_version_stream_and_can_retry(cold_api, published, monkeypatch):
    api = cold_api
    responses = []
    original = api.objects._version_response
    transfer = transfers.Transfers.put_stream

    def record(operation, key, version):
        response = original(operation, key, version)
        if key.endswith(".npz"):
            responses.append(response["Body"])
        return response

    def interrupt(self, upload, project, actor, path, stream):
        if path.endswith(".npz"):
            assert stream.read(2) == b"PK"
            raise CancelledError()
        return transfer(self, upload, project, actor, path, stream)

    with monkeypatch.context() as changes:
        changes.setattr(api.objects, "_version_response", record)
        changes.setattr(transfers.Transfers, "put_stream", interrupt)
        with pytest.raises(CancelledError):
            api.service.download(published.manifest["id"], streaming=True)
    assert len(responses) == 1 and responses[0].closed
    assert not api.frozen.committed and not api.calls and not list(api.service.datasets.iterdir())
    assert api.client.get(api.base + "/download").status_code == 200


def test_volume_backed_download_keeps_local_source(cold_api, published, tmp_path):
    api = cold_api
    dataset = published.manifest["id"]
    source = api.service.dataset_directory(dataset)
    api.service.domain_files = None
    api.service.records.database = None
    api.objects.reads.clear()
    response = api.client.get(api.base + "/download")
    assert response.status_code == 200 and api.calls == ["dataset_download"]
    assert not api.objects.reads
    assert all(path.is_relative_to(source) and path.is_file() for path in api.staged[0].values())
    path = api.service.root / "exports" / (dataset + ".zip")
    assert path.read_bytes() == response.content
    check_download(path, tmp_path / "reopened", published.manifest)


@pytest.mark.parametrize("suffix", ["json", "npz"])
def test_download_rejects_crossed_episode_bindings_before_array_transfer(cold_api, published, suffix):
    api = cold_api
    base = f"datasets/{published.manifest['id']}/episodes/"
    first, = published.lookup(base + "candidate-000000." + suffix)
    other = base + "candidate-000001." + suffix

    def swapped(name, tree=False):
        return [dict(first, path=other) if row["path"] == other else row for row in published.lookup(name, tree)]

    api.service.domain_files.lookup = swapped
    assert api.client.get(api.base + "/download").status_code == 409
    assert not api.calls and not any(name.endswith(".npz") for name, _ in api.objects.reads)


@pytest.mark.parametrize("fault", ["missing", "wrong_version", "corrupt"])
def test_cold_reader_rejects_invalid_second_array(cold_api, published, fault, monkeypatch):
    api = cold_api
    dataset = published.manifest["id"]
    key = f"data/datasets/{dataset}/episodes/candidate-000001.npz"
    if fault == "missing":
        del api.objects.bodies[key, "published"]
    elif fault == "corrupt":
        api.objects.bodies[key, "published"] = api.objects.bodies[key, "latest"]
    else:
        original = api.objects._version_response

        def wrong_version(operation, name, version):
            response = original(operation, name, version)
            if name == key:
                response["VersionId"] = "latest"
            return response

        monkeypatch.setattr(api.objects, "_version_response", wrong_version)
    assert api.client.get(api.base + "/episodes/candidate-000001").status_code == 409
    with pytest.raises(HTTPException) as rejected:
        api.service.download(dataset, streaming=True)
    assert rejected.value.status_code == 409
    cause = rejected.value.__cause__
    message = {"missing": "No such version", "wrong_version": "version or length differs", "corrupt": "checksum differs"}
    assert isinstance(cause, ValueError) and message[fault] in str(cause)
    assert not api.calls and not list(api.service.datasets.iterdir())


@pytest.mark.parametrize("limit", ["MAX_FILES", "max_bytes", "MAX_JSON"])
def test_download_rejects_over_budget_before_array_transfer(cold_api, published, monkeypatch, limit):
    api = cold_api
    prefix = "data/datasets/" + published.manifest["id"] + "/"
    size = sum(len(raw) for (key, version), raw in api.objects.bodies.items()
               if key.startswith(prefix) and version == "published")
    if limit == "max_bytes":
        monkeypatch.setattr(api.service.domain_files.store, "max_bytes", size + 1)
    else:
        monkeypatch.setattr(download_sources, limit, 5 if limit == "MAX_FILES" else 1)
    assert api.client.get(api.base + "/download").status_code == 413
    assert not api.calls and not any(name.endswith(".npz") for name, _ in api.objects.reads)
    assert not list(api.service.datasets.iterdir())


@pytest.mark.parametrize("fault", ["full", "rebind", "stop", "dispatch"])
def test_download_releases_own_inputs_and_lease_after_failure(cold_api, published, monkeypatch, fault):
    api = cold_api
    dataset = published.manifest["id"]
    leases = []
    staged = []

    @contextmanager
    def lease(name, *, exclusive):
        assert name == dataset and not exclusive and not leases
        leases.append(name)
        try:
            yield True
        finally:
            leases.pop()

    def write(path, data):
        if not path.parent.name.startswith("dataset-download-"):
            return original(path, data)
        assert leases == [dataset]
        staged.append(path)
        assert path.name == "manifest.json"
        if fault == "full":
            raise OSError(errno.ENOSPC, "disk full")
        return original(path, data)

    chunks = api.objects.chunks

    def fetch_blocks(key, *args):
        if key != "dataset.zip":
            assert leases == [dataset]
        for block in chunks(key, *args):
            if key.endswith("candidate-000001.npz") and fault == "stop":
                api.service.stop.set()
            yield block

    def interrupt(*args, inputs, **kwargs):
        assert leases == [dataset] and all(isinstance(source, StreamInput) for source in inputs.values())
        raise CancelledError()

    def lookup(name, tree=False):
        rows = published.lookup(name, tree)
        if api.frozen.committed:
            return [dict(row, revision=2) for row in rows]
        return rows

    original = Path.write_bytes
    with monkeypatch.context() as changes:
        changes.setattr(api.service.records.database, "dataset_access", lease)
        changes.setattr(Path, "write_bytes", write)
        changes.setattr(api.objects, "chunks", fetch_blocks)
        changes.setattr(api.service, "stop", Event())
        if fault == "dispatch":
            changes.setattr(runner, "RemoteWorkerRunner", lambda _: SimpleNamespace(run=interrupt))
            with pytest.raises(CancelledError):
                api.service.download(dataset, streaming=True)
        else:
            if fault == "rebind":
                changes.setattr(api.service.domain_files, "lookup", lookup)
            status = {"full": 507, "rebind": 409, "stop": 503}[fault]
            assert api.client.get(api.base + "/download").status_code == status
    assert not leases and staged and not any(path.parent.exists() for path in staged)
    assert not api.calls and not list(api.service.datasets.iterdir())
    assert api.client.get(api.base + "/download").status_code == 200


@pytest.mark.parametrize("committed", [True, False])
def test_reused_input_requires_original_version_eof(cold_api, published, committed):
    api = cold_api
    assert api.client.get(api.base + "/download").status_code == 200
    api.frozen.committed = committed  # An open upload may already have a version for every member.
    key = f"data/datasets/{published.manifest['id']}/episodes/candidate-000001.npz"
    api.objects.reads.clear()
    api.objects.bodies[key, "published"] = api.objects.bodies[key, "latest"]
    assert api.client.get(api.base + "/download").status_code == 409
    assert api.objects.reads.count((key, "published")) == 1
    assert api.calls == ["dataset_download"]
    api.objects.bodies[key, "published"] = published.bodies[key, "published"]
    assert api.client.get(api.base + "/download").status_code == 200
    assert len(api.frozen.keys) == 3 and len(set(api.frozen.keys)) == 1
    assert api.frozen.committed and not list(api.service.datasets.iterdir())


def test_download_budget_tracks_profile_and_declared_bytes_before_array_get(cold_api, published, monkeypatch):
    """Use synthetic declarations, not hundreds of MiB of real test data."""
    api = cold_api
    files = api.service.domain_files
    prefix = "datasets/" + published.manifest["id"] + "/"
    rows = {row["path"]: row.copy() for row in published.lookup(prefix[:-1], tree=True)}
    first = next(iter(rows.values()))
    ref = artifact_ref("default", first["artifact_id"], first["revision"])
    revision = published.resolve("default", ref)
    entries = {row["path"]: row.copy() for row in revision["files"]}

    def resize(name, size, checksum):
        row = rows[prefix + name]
        for target in (row, entries[row["file_path"]]):
            target.update(size_bytes=size, sha256=checksum)

    def replace(name, document):
        document["sha256"] = digest({k: v for k, v in document.items() if k != "sha256"})
        raw = canonical(document)
        api.objects.bodies["data/" + prefix + name, "published"] = raw
        resize(name, len(raw), sha256(raw).hexdigest())

    manifest = json.loads(api.objects.bodies["data/" + prefix + "manifest.json", "published"])
    for episode in manifest["episodes"]:
        name = episode["path"]
        index = json.loads(api.objects.bodies["data/" + prefix + name, "published"])
        manifest["size_bytes"] += 300 * MIB - index["size_bytes"]
        index["size_bytes"] = 300 * MIB
        resize(index["array_file"], index["size_bytes"], index["array_sha256"])
        replace(name, index)
        episode["sha256"] = index["sha256"]
    replace("manifest.json", manifest)
    files.lookup = lambda name, tree: list(rows.values())
    files.store.resolve = lambda project, key: dict(revision, files=list(entries.values()))
    profile = cpu_profile()
    monkeypatch.setattr(published.cluster, "profile_for", lambda *args, **kwargs: profile)
    # Reach the actual upload boundary above 512 MiB. The fake object's bytes
    # deliberately do not claim to be large or provide a valid native result.
    monkeypatch.setattr(api.frozen, "open_upload", Mock(side_effect=CancelledError))
    with pytest.raises(CancelledError):
        api.service.download(manifest["id"], streaming=True)
    plan = api.frozen.open_upload.call_args.args[3]
    assert sum(f["size_bytes"] for f in plan if f["path"].endswith(".npz")) == 600 * MIB
    profile.resources.ephemeral_storage_mib = 1200
    assert api.client.get(api.base + "/download").status_code == 413
    assert api.frozen.open_upload.call_count == 1
    assert not any(key.endswith(".npz") for key, _ in api.objects.reads)


@pytest.mark.parametrize("size", [13, 2 * MIB, 2 * MIB + 13])
@pytest.mark.parametrize("fault", ["ok", "wrong-bytes", "extra-after-length", "truncated"])
def test_bounded_download_finishes_only_after_verified_eof(monkeypatch, size, fault):
    source = OfflineVersions()
    raw = b"a" * size
    body = BytesIO({"ok": raw, "wrong-bytes": b"b" + raw[1:], "extra-after-length": raw + b"!",
                    "truncated": raw[:-1]}[fault])
    response = {"VersionId": "v1", "ContentLength": size, "Body": body}
    monkeypatch.setattr(source, "_version_response", Mock(return_value=response))
    stream = source.chunks("dataset.zip", "v1", size, sha256(raw).hexdigest())
    received = []
    if fault == "ok":
        for data in stream:
            received.append(data)
            assert 0 < len(data) <= MIB
        assert b"".join(received) == raw
    else:
        with pytest.raises(ValueError, match="exceeds|checksum"):
            received.extend(stream)
        assert sum(map(len, received)) < size
    assert body.closed


def test_streamed_multipart_reads_are_bounded_and_interleaved(monkeypatch):
    events = []
    part_size = 2 * MIB
    raw = b"a" * part_size + b"b" * 19
    source = OfflineVersions()
    source.bodies["episode", "v1"] = raw

    def blocks():
        for block in source.chunks("episode", "v1", len(raw), sha256(raw).hexdigest()):
            events.append(("read", len(block)))
            yield block

    def ticket(*args, part=None, **kwargs):
        if not part:
            return {"multipart": True, "parts": 2, "part_size": part_size}
        return {"url": part, "size_bytes": part_size if part == 1 else 19}

    def send(part, data):
        assert data == raw[(part - 1) * part_size:part * part_size]
        events.append(("sent", len(data)))

    monkeypatch.setattr(transfers, "send_part", send)
    transfer = transfers.Transfers(OfflineInputs(), controller=True)
    transfer.ticket = ticket
    transfer.progress = Mock(return_value={"state": "OPEN", "parts": []})
    transfer.complete = Mock()
    with BufferedReader(download_sources._VersionReader(blocks(), Event()), MIB) as stream:
        transfer.put_stream("test", "default", "input-staging", "member", stream)
    assert events == [("read", MIB), ("read", MIB), ("sent", part_size), ("read", 19), ("sent", 19)]
    transfer.complete.assert_called_once()
