"""Offline import publication and HTTP reads on a different, initially empty API root.

Use the worker handlers and exact-version reader, with in-memory substitutes
for the object transport, task ledger and PG domain bindings.
"""

from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.cluster_execution import runner
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.sealed_files import SealedFiles
from local_platform.cluster_execution.artifact_store.storage import ObjectVersionMissing, S3Versions, version_identity
from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
from local_platform.cluster_execution.models import document_digest
from local_platform.data_assets.dataset import export_dataset
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation_control.import_requests import DatasetImports
from local_platform.generation_control.preview import mount_preview_api
from local_platform.generation_control.service import GenerationService
from local_platform.native.content import file_digest
from .cpu_dataset_transfer import check_download, check_frame, sample_dataset, worker


def cpu_profile():
    return SimpleNamespace(id="cpu-data", image="example/worker-data@sha256:" + "a" * 64, sha256="b" * 64,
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
    files = DomainFiles(SimpleNamespace(objects=objects, resolve=published.resolve), tmp_path / "empty-api")
    files.lookup = published.lookup
    service = GenerationService(SimpleNamespace(directory=files.root, domain_files=files,
                                                cluster_execution=published.cluster), list)
    service.import_requests = SimpleNamespace(preview=lambda _: published.preview)
    service.records.database = SimpleNamespace(dataset_access=Mock(side_effect=lambda *a, **kw: nullcontext()))
    app = FastAPI()
    mount_generation_api(app, service)
    mount_preview_api(app, service)
    calls = []

    def run(scope, identifier, handler, invocation, *, inputs, route, **kwargs):
        assert scope == route
        if scope == "dataset_preview":
            assert handler == "dataset.preview" and invocation["episode_id"] == "candidate-000001"
            assert set(inputs) == {"dataset/manifest.json", "dataset/episodes/candidate-000001.json",
                                   "dataset/episodes/candidate-000001.npz"}
        else:
            assert scope == "dataset_download" and handler == "cli.dataset_transfer"
        calls.append(scope)
        output, result, sealed = worker(tmp_path / identifier, handler, invocation, inputs)
        rows = objects.seal(output, sealed)
        return runner.VerifiedRemoteResult(Mock(spec=runner.RemoteHandle), {}, result, None, sealed,
                                           _objects=SealedFiles(objects, rows))

    monkeypatch.setattr(runner, "RemoteWorkerRunner", lambda _: SimpleNamespace(run=run))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, service=service, objects=objects, calls=calls,
                              base="/api/datasets/" + published.manifest["id"])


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
    with pytest.raises(ValueError, match="No such version|version or length differs|checksum differs"):
        api.service.download(dataset, streaming=True)
    assert not api.calls and not list(api.service.datasets.rglob(".object-*"))
