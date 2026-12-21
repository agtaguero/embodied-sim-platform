"""One real CPU import across isolated API roots, PG and S3. Kubernetes events are simulated."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx

from local_platform.app.factory import run_domain_controller
from local_platform.app.orchestrator import Orchestrator
from local_platform.app.split_api import create_api
from local_platform.cluster_execution import KubernetesClient
from local_platform.cluster_execution.artifacts import bundle_inputs, file_identity, ordinary
from local_platform.cluster_execution.artifact_store.worker_io import stage, upload_outputs
from local_platform.cluster_execution.worker import _sealed_completion
from local_platform.data_assets.dataset import export_dataset
from local_platform.persistence.controller_lease import domain_term
from local_platform.persistence.postgres import connect
from tests.cluster_execution import cpu_dataset_transfer as cpu
from tests.cluster_execution.test_postgres_tasks import worker_finished
from tests.control_plane import test_postgres_public_domains as domains


public_environment = domains.public_environment
objects = domains.objects
api_db = domains.api_db
base_rig = domains.base_rig


def configure_import(*, exporter=False):
    path = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    config = json.loads(path.read_bytes())
    profile, = config["profiles"]
    handlers = {"cli.dataset_transfer", "dataset.preview", "dataset.inspect", "dataset.import_inspected"}
    profile["handlers"] = sorted(handlers.union(profile["handlers"]))
    config["routes"].update(dataset_import=profile["id"], dataset_inspection=profile["id"],
                            dataset_preview=profile["id"], dataset_download=profile["id"])
    if exporter:
        config["profiles"].append(dict(profile, id="cpu-export", handlers=["cli.dataset_export"],
                                       image="test/worker-lerobot-export@sha256:" + "c" * 64))
        config["routes"]["dataset_export"] = "cpu-export"
    path.write_text(json.dumps(config))


def submission(tmp_path):
    folder = tmp_path / "client"
    folder.mkdir()
    archive = folder / "input.zip"
    export_dataset(cpu.sample_dataset(folder), archive)
    content = archive.read_bytes()
    checksum = sha256(content).hexdigest()
    return content, checksum


def retry_upload(client, archive):
    response = client.post("/api/datasets/import", content=archive, headers={
        "Content-Type": "application/zip", "Prefer": "respond-async", "Idempotency-Key": "once"})
    assert response.status_code == 202
    first = response.json()
    assert first["status"] == "QUEUED" and first["task_action"] == "cancel"
    task = "/api/v2/tasks/" + first["task_id"]
    cancelled = client.post(task + "/cancel", headers={"Idempotency-Key": "cancel-upload"},
                            json={"expected_revision": first["task_revision"]})
    assert cancelled.status_code == 202 and cancelled.json()["status"] == "CANCELLED"
    stopped = client.get(first["status_url"]).json()
    assert stopped["task_action"] == "retry" and stopped["task_revision"] > first["task_revision"]
    retry = client.post(task + "/retry", headers={"Idempotency-Key": "retry-upload"},
                        json={"expected_revision": stopped["task_revision"]})
    assert retry.status_code == 202 and retry.json()["status"] == "QUEUED"
    resumed = client.get(first["status_url"]).json()
    assert resumed["task_revision"] > stopped["task_revision"]
    assert resumed["id"] == first["id"] and resumed["task_id"] == first["task_id"]
    return resumed


def finish_worker(api, owner, kube, task_id, root, handler, *, archive_sha256=None):
    assert owner.reconcile_once()
    task = api.get("/api/v2/tasks/" + task_id).json()
    aid = task["current_attempt_id"]
    attempt = owner.executor.store.get(aid)
    envelope = attempt["envelope"]
    assert envelope["handler"] == handler
    if handler == "cli.dataset_export":
        assert envelope["profile_id"] == "cpu-export"
        assert envelope["image_digest"] == "test/worker-lerobot-export@sha256:" + "c" * 64
    pod = kube.pod(kube.objects["jobs"][attempt["job_name"]], phase="Pending")
    owner.reconcile_once()
    uid = pod["metadata"]["uid"]
    token = owner.executor.store.worker_token(aid)

    def call(operation, **fields):
        response = api.post(f"/internal/v1/attempts/{aid}/{operation}",
                            headers={"Authorization": "Bearer " + token},
                            json={"pod_uid": uid, "fencing_token": attempt["fencing_token"], **fields})
        assert response.status_code == 200, (operation, response.status_code)
        return response.json()

    incoming = root / "staging"
    incoming.mkdir()
    callbacks = SimpleNamespace(bootstrap_wait=60, call=call)
    stage(envelope, callbacks, incoming)
    payload = envelope["payload"]
    spec, files = bundle_inputs(payload, incoming / "bundle")
    # This temporary staging tree has no Pod read-only remount. Check the staged bytes
    # before sending just the declared inputs to the CPU handler fixture.
    inputs = {row["path"]: ordinary(files, row["path"]) for row in spec["files"]}
    assert spec["files"] == [{"path": key, **file_identity(path)} for key, path in inputs.items()]
    if archive_sha256:
        assert sha256(inputs["archive.zip"].read_bytes()).hexdigest() == archive_sha256
    pod["status"]["phase"] = "Running"
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": 1,
                "memory_limit_mib": 512, "gpu_devices": [], "cuda_visible_uuids": [],
                "image_digest": envelope["image_digest"]}
    call("grant", evidence=evidence)
    folder, result, _ = cpu.worker(root / "worker", handler, payload["invocation"], inputs)
    if archive_sha256:
        assert result["value"]["manifest"]["source_archive_sha256"] == archive_sha256
        assert result["value"]["initial_preview"]["episode_id"] == "candidate-000000"
    completion = _sealed_completion(folder, result, envelope, uid, evidence)
    manifest = json.loads((folder / "artifact-manifest.json").read_bytes())
    completion.update(upload_outputs(callbacks, SimpleNamespace(check=lambda: call("heartbeat")),
                                     folder, manifest, completion["artifacts"]))
    completion["output_directory"] = str(Path(owner.executor.configuration.output_root) / attempt["scope"] /
                                         attempt["run_id"] / aid / uid)
    call("complete", result=completion)
    worker_finished(SimpleNamespace(kube=kube), attempt, pod)
    owner.reconcile_once()
    owner.reconcile_once()
    return aid


@contextmanager
def controller_for(postgres_credentials, kube, tmp_path, monkeypatch, *, controller_root=None):
    credential, signing = postgres_credentials
    root = controller_root or tmp_path / "controller"
    with monkeypatch.context() as controller:
        controller.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
        controller.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing))
        controller.setenv("SIM_PLATFORM_DATA", str(root))
        controller.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(tmp_path / "controller-cache"))
        controller.setattr(KubernetesClient, "from_configuration", staticmethod(lambda cfg: KubernetesClient(
            "https://kube.example", cfg.namespace, client=httpx.Client(transport=kube.transport))))
        with closing(Orchestrator.from_environment()) as owner:
            yield owner


def publish(api, ticket, postgres_credentials, kube, tmp_path, monkeypatch, checksum, *, controller_root=None):
    with controller_for(postgres_credentials, kube, tmp_path, monkeypatch, controller_root=controller_root) as owner:
        root = owner.executor.store.directory
        aid = finish_worker(api, owner, kube, ticket["task_id"], tmp_path,
                            "dataset.import_inspected", archive_sha256=checksum)
        finalizing = api.get(ticket["status_url"]).json()
        assert finalizing["status"] == "FINALIZING" and finalizing["attempt_id"] == aid
        with domain_term(root, owner.term), run_domain_controller(root, owner.service, owner.domain_ownership):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                state = api.get(ticket["status_url"]).json()
                if state["status"] != "FINALIZING":
                    break
                time.sleep(.1)
            assert state["status"] == "READY" and not state["data_asset_registration_error"], state["status"]
    return state


def read_cold(api, receipt, checksum):
    assert api.get(receipt["status_url"]).json() == receipt
    item = "/api/datasets/" + receipt["dataset_id"]
    response = api.get(item)
    assert response.status_code == 200
    data = response.json()
    assert data["source_archive_sha256"] == checksum and data["accepted_episodes"] == 2
    assert data["native_success_verified"] is False
    image = api.get(item + "/episodes/candidate-000000/frame", params={"field": "obs__rgb", "index": 1})
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    cpu.check_frame(image.content, 120)


def serve_reader(owner, api, kube, db, root, fetch):
    """Drive worker callbacks while a loopback replica waits for synchronous data processing."""
    handlers = {"dataset_preview": "dataset.preview", "dataset_download": "cli.dataset_transfer",
                "dataset_export": "cli.dataset_export"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(fetch)
        deadline = time.monotonic() + 25
        dispatched = []
        while not reply.done() and time.monotonic() < deadline:
            tasks = db.execute("SELECT id::text,scope FROM tasks WHERE status='QUEUED' "
                               "AND scope IN ('dataset_preview','dataset_download','dataset_export')").fetchall()
            if not tasks:
                time.sleep(.05)
                continue
            (task_id, scope), = tasks
            directory = root / task_id
            directory.mkdir()
            dispatched.append(finish_worker(api, owner, kube, task_id, directory, handlers[scope]))
        return reply.result(timeout=5), dispatched


def check_remote_reads(api, ticket, credentials, kube, tmp_path, monkeypatch):
    item = "/api/datasets/" + ticket["dataset_id"]
    episode = item + "/episodes/candidate-000001"
    manifest = json.loads((tmp_path / "worker/output/data/datasets" / ticket["dataset_id"] / "manifest.json").read_bytes())
    with controller_for(credentials, kube, tmp_path, monkeypatch) as owner, connect(credentials[0]) as db:
        def fetch(path):
            return serve_reader(owner, api, kube, db, tmp_path, lambda: api.get(path, timeout=30))

        details, metadata = fetch(episode)
        assert details.status_code == 200 and details.json()["frames"] == 3
        image, frames = fetch(episode + "/frame?field=obs__rgb&index=1")
        assert image.status_code == 200
        cpu.check_frame(image.content, 210)
        cached, extra = fetch(episode + "/frame?field=obs__rgb&index=0")
        assert cached.status_code == 200 and not extra
        cpu.check_frame(cached.content, 0)
        response, downloads = fetch(item + "/download")
        assert response.status_code == 200
        assert len(metadata) == len(frames) == len(downloads) == 1
        assert len(set(metadata + frames + downloads)) == 3
        assert response.headers["etag"] == '"' + sha256(response.content).hexdigest() + '"'
        destination = tmp_path / "download.zip"
        destination.write_bytes(response.content)
        cpu.check_download(destination, tmp_path / "reopened", manifest)
        return request_training_export(owner, api, kube, db, tmp_path, ticket, manifest)


def request_training_export(owner, api, kube, db, work, ticket, manifest):
    path = "/api/datasets/" + ticket["dataset_id"] + "/exports"
    exported, attempts = serve_reader(owner, api, kube, db, work, lambda: api.post(
        path, json={"format": "native_hdf5"}, timeout=30))
    assert exported.status_code == 201 and len(attempts) == 1
    assert exported.json()["dataset_sha256"] == manifest["sha256"]
    assert not list((work / "reader/datasets").rglob("*.npz"))
    assert db.execute(
        """SELECT t.status,p.result_slot FROM tasks t JOIN publications p ON p.task_id=t.id
           WHERE t.scope='dataset_export' AND p.attempt_id=%s""", (attempts[0],)
    ).fetchall() == [("SUCCEEDED", "execution-output")]
    return exported.json()


def check_training_export(api, receipt, manifest):
    """Read the bound HDF5 from another replica without the exporting process's cache."""
    import io
    import h5py

    response = api.get(receipt["download_url"])
    assert response.status_code == 200 and len(response.content) == receipt["size_bytes"]
    assert response.headers["etag"] == '"' + sha256(response.content).hexdigest() + '"'
    with h5py.File(io.BytesIO(response.content)) as archive:
        assert json.loads(archive.attrs["manifest_json"]) == manifest
        assert manifest["native_success_verified"] is False
        assert archive["data"].attrs["total"] == 4
        for n, green in enumerate((120, 210)):
            assert archive[f"data/demo_{n}/obs__rgb"][1, 0, 0, 1] == green


def check_reinspection(store, dataset_id, tmp_path):
    """Use a fresh replica. A warm file must not vouch for its missing S3 version."""
    from unittest.mock import patch

    import pytest

    from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
    from local_platform.cluster_execution.artifact_store.storage import ObjectVersionMissing

    files = DomainFiles(store, tmp_path / "inspector")
    directory = files.root / "datasets" / dataset_id
    inventory = json.loads((tmp_path / "worker/output/data/inspection.json").read_bytes())["result"]["files"]
    assert len(inventory) == 5
    storage = store.objects
    with (patch.object(store, "resolve", wraps=store.resolve) as resolve,
          patch.object(storage, "exact", wraps=storage.exact) as transfer,
          patch.object(storage, "confirm_version", wraps=storage.confirm_version) as confirm):
        files.hydrate_inventory(directory, inventory)
        assert (resolve.call_count, transfer.call_count, confirm.call_count) == (1, 5, 0)
        files.hydrate_inventory(directory, inventory)
        assert (resolve.call_count, transfer.call_count, confirm.call_count) == (2, 5, 5)
    target = next(directory / row["path"] for row in inventory if row["format"] == "npz")
    original = file_identity(target)
    row, = files.lookup(files.name(target))
    retained = files._entry(row)
    assert storage.bucket.startswith("sim-test-")
    storage.client.put_object(Bucket=storage.bucket, Key=retained["object_key"], Body=b"later")
    files.hydrate_inventory(directory, inventory)
    storage.client.delete_object(Bucket=storage.bucket, Key=retained["object_key"], VersionId=retained["version_id"])
    with pytest.raises(ObjectVersionMissing):
        files.hydrate_inventory(directory, inventory)
    assert file_identity(target) == original


def test_one_upload_reaches_cold_preview_after_cancel_and_retry(
        public_environment, base_rig, postgres_credentials, tmp_path, monkeypatch):
    configure_import(exporter=True)
    content, checksum = submission(tmp_path)
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "uploader"))
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(tmp_path / "initial-cache"))
    with TestClient(create_api(), headers=public_environment) as client:
        ticket = retry_upload(client, content)
        receipt = publish(client, ticket, postgres_credentials, base_rig.kube, tmp_path, monkeypatch, checksum)

    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "reader"))
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(tmp_path / "cold-cache"))
    with domains.live_replica(tmp_path / "reader", public_environment) as cold:
        read_cold(cold, receipt, checksum)
        exported = check_remote_reads(cold, receipt, postgres_credentials, base_rig.kube, tmp_path, monkeypatch)
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(tmp_path / "export-cache"))
    with domains.live_replica(tmp_path / "export-reader", public_environment) as other:
        manifest_path = tmp_path / "worker/output/data/datasets" / receipt["dataset_id"] / "manifest.json"
        check_training_export(other, exported, json.loads(manifest_path.read_bytes()))
    with connect(postgres_credentials[0]) as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE scope='dataset_import'").fetchone() == (1,)
        assert db.execute("SELECT task_id::text,archive_sha256,dataset_id FROM dataset_import_requests").fetchall() == [
            (ticket["task_id"], checksum, receipt["dataset_id"])]
    with controller_for(postgres_credentials, base_rig.kube, tmp_path, monkeypatch) as owner:
        check_reinspection(owner.executor.artifacts, receipt["dataset_id"], tmp_path)
