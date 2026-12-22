"""Joint recovery requires the same provider versions as the restored business rows."""

from hashlib import sha256
import json
import shutil

import pytest

from tests.control_plane import test_postgres_artifacts as artifacts

base_rig = artifacts.base_rig
controllers = artifacts.controllers
objects = artifacts.objects


@pytest.mark.parametrize("preflight", ["legacy-manifest", "ambient-source"])
def test_restore_verifies_versions_again_before_admission(postgres_credentials, empty_postgres_target,
                                                           controllers, objects, tmp_path, monkeypatch, preflight):
    from botocore.exceptions import ClientError
    from local_platform.cluster_execution.artifact_store.garbage import discard_upload
    from local_platform.cluster_execution.artifact_store.materialize import import_files
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.migration.importer import activate
    from local_platform.migration.postgres_backup import backup, restore, resume
    from local_platform.migration.reverse import freeze_target
    from local_platform.migration.snapshot import encoded, write_document
    from local_platform.persistence.freeze import claim_application_root
    from local_platform.persistence.postgres import connect

    db = postgres_credentials[0]
    secret, storage = objects
    store = ArtifactStore(controllers[0].store, storage)
    activate(db, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_ARTIFACT_ALLOW_HTTP", "1")
    monkeypatch.delenv("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE", raising=False)
    source = tmp_path / "cold-control"
    source.mkdir()
    claim_application_root(source).close()
    item = import_files(store, "default", "owner", "frozen", {"model/manifest.txt": b"original"}, metadata={"run": "one"})
    pending = store.open_upload("default", "owner", "in-flight", [])
    with pytest.raises(RuntimeError, match="Drain"):
        freeze_target(db, source)
    discard_upload(store, pending["upload_id"], "default", "owner")
    freeze_target(db, source)
    vault = tmp_path / "vault"
    with pytest.raises(RuntimeError, match="credential"):
        backup(db, source, vault)
    assert not vault.exists()
    receipt = backup(db, source, vault, object_credential=secret)
    assert receipt["object_revisions"] == 1
    revision, = json.loads((vault / "recovery.json").read_bytes())["object_revisions"]
    file, = revision["files"]
    assert revision["ref"] == item["ref"] and file["size_bytes"] == 8
    later = storage.client.put_object(Bucket=storage.bucket, Key=file["object_key"], Body=b"replaced")["VersionId"]
    assert later != file["version_id"]
    restored = tmp_path / "restored"
    monkeypatch.setenv("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE", str(secret))
    if preflight == "legacy-manifest":
        legacy = tmp_path / "legacy-vault"
        shutil.copytree(vault, legacy)
        manifest = json.loads((legacy / "recovery.json").read_bytes())
        del manifest["object_revisions"], manifest["sha256"]
        manifest["schema"] = "sim-platform-pg-backup.v1"
        manifest["sha256"] = sha256(encoded(manifest)).hexdigest()
        write_document(legacy / "recovery.json", manifest)
        with pytest.raises(ValueError, match="object"):
            restore(empty_postgres_target, legacy, restored, object_credential=secret)
    else:
        with pytest.raises(RuntimeError, match="credential"):
            restore(empty_postgres_target, vault, restored)
    assert not restored.exists()
    with connect(empty_postgres_target) as target:
        assert target.execute("SELECT to_regclass('sim_platform.domain_authority')").fetchone() == (None,)
    result = restore(empty_postgres_target, vault, restored, object_credential=secret, recovery_sha256=receipt["sha256"])
    assert result["sha256"] == receipt["sha256"]
    with pytest.raises(RuntimeError, match="credential"):
        resume(empty_postgres_target, vault, restored)
    storage.client.delete_object(Bucket=storage.bucket, Key=file["object_key"], VersionId=file["version_id"])
    with pytest.raises((ClientError, ValueError)):
        resume(empty_postgres_target, vault, restored, object_credential=secret)
    with connect(empty_postgres_target) as recovered_db:
        assert recovered_db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone() == ("FROZEN",)


def _offline_export(source, monkeypatch):
    import secrets
    from fastapi.testclient import TestClient
    from local_platform.app.factory import create_app
    from tests.generation.test_generation_dataops import dataset

    token = secrets.token_hex(32)
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    with TestClient(create_app(source), headers={"Authorization": "Bearer " + token}) as client:
        manifest, arrays, _ = dataset(client.app.state.generation)
        reply = client.post("/api/datasets/example/exports", json={"format": "native_hdf5"})
        assert reply.status_code == 201, reply.text
        url = reply.json()["download_url"]
        content = client.get(url)
        assert content.status_code == 200
        return manifest, arrays, url, content.content


def _cold_read(api, manifest, arrays, url, content):
    from io import BytesIO
    import h5py
    import numpy as np

    part = api.get(url, headers={"Range": "bytes=1-4"})
    assert part.status_code == 206 and part.content == content[1:5]
    response = api.get(url)
    assert response.status_code == 200 and response.content == content
    assert response.headers["etag"] == part.headers["etag"] == '"' + sha256(content).hexdigest() + '"'
    with h5py.File(BytesIO(response.content)) as file:
        assert json.loads(file.attrs["manifest_json"]) == manifest
        episode = file["data/demo_0"]
        assert episode.attrs["num_samples"] == 2
        for key, values in arrays.items():
            np.testing.assert_array_equal(episode[key][:], values)
            assert episode[key].dtype == values.dtype


def _historical_validation(root):
    """Synthetic metadata only. A later job on one image cannot qualify another."""
    from local_platform.generation.acceptance import NATIVE_POLICY
    from local_platform.generation.native_validation import index_path
    from local_platform.native.content import canonical, digest

    record = dict(schema_version="native-generation-validation.v1", acceptance_policy=NATIVE_POLICY,
                  recipe_id="fixture-recipe", job_id="gen-later", identity_sha256=digest("source-image"),
                  validation_scope="native_workbench", native_execution_performed=True, status="passed",
                  target_episodes=1, accepted_episodes=1, target_reached=True, minimum_successful_episodes=1,
                  export={"verification": dict(verified=True, lerobot_version="0.4.4", episodes=1, frames=2,
                                               camera_keys=["fixture"], export_code_sha256=digest("source-export"))})
    record["sha256"] = digest(record)
    index = index_path(root, record["recipe_id"])
    report = root / "generation/native-validation-records/gen-later.json"
    retained = {index: canonical({"job_id": record["job_id"], "record_sha256": record["sha256"]}),
                report: canonical(record)}
    for path, payload in retained.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return {path.relative_to(root): payload for path, payload in retained.items()}


def _cold_validation(root, retained, headers, monkeypatch):
    from fastapi.testclient import TestClient
    from local_platform.app.split_api import create_api
    from local_platform.generation.native_validation import inspect_evidence, service_evidence
    from local_platform.native.content import digest

    assert not root.exists()
    with monkeypatch.context() as reader:
        reader.setenv("SIM_PLATFORM_DATA", str(root))
        reader.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(root.parent / "validation-cache"))
        with TestClient(create_api(), headers=headers) as api:
            generation = api.app.state.generation
            target = digest("target-image")
            assert service_evidence(generation, "fixture-recipe", target, job_id="gen-missing") is None
            proof, reason = inspect_evidence(root, "fixture-recipe", target, records=generation.records,
                                             domain_files=generation.domain_files)
            assert proof == {} and "不匹配" in reason
            assert {path: (root / path).read_bytes() for path in retained} == retained
            assert not (root / "generation/native-validation-records/gen-missing.json").exists()


def test_cold_read_after_cutover_write_and_joint_restore(
    postgres_credentials, empty_postgres_target, controllers, objects, tmp_path, monkeypatch
):
    """Old downloads and post-cutover receipts survive losing the original file roots."""
    _joint_restore(postgres_credentials, empty_postgres_target, controllers, objects, tmp_path, monkeypatch)


def restore_after_interrupt(credential, vault, files, options, monkeypatch):
    """Lose the controller volume publication after the real database commit."""
    from local_platform.migration import postgres_backup as recovery
    from local_platform.persistence.postgres import connect

    def interrupt(staging, target):
        assert (staging / "database-authority.json").is_file() and target == files
        raise OSError("interrupted before volume publication")

    with monkeypatch.context() as fault:
        fault.setattr(recovery, "publish_new", interrupt)
        with pytest.raises(OSError, match="before volume publication"):
            recovery.restore(credential, vault, files, **options)
    assert not files.exists()
    report, _ = recovery.read_recovery(vault, recovery_sha256=options["recovery_sha256"])
    with connect(credential) as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        recovery.check_database(db, report)
        assert recovery.check_catalogue(db, report) == report["object_revisions"]

    with monkeypatch.context() as retry:
        retry.setattr(recovery, "pg_tool", lambda _: pytest.fail("database restored twice"))
        return recovery.restore(credential, vault, files, **options)


def read_write_on_replica(credential, signing, ctl, root, tmp_path, monkeypatch, headers, original):
    from local_platform.persistence.postgres import connect
    from tests.control_plane import test_postgres_dataset_roundtrip as cpu
    from tests.control_plane import test_postgres_public_domains as public

    work = tmp_path / "after-recovery"
    work.mkdir()
    cpu.configure_import(exporter=True)
    content, checksum = cpu.submission(work)
    with public.live_replica(work / "uploader", headers) as api:
        ticket = cpu.retry_upload(api, content)
        receipt = cpu.publish(api, ticket, (credential, signing), ctl.kube, work, monkeypatch,
                              checksum, controller_root=root)
    fresh = work / "empty-cache"
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(fresh))
    assert not fresh.exists()
    with public.live_replica(work / "reader", headers) as api:
        cpu.read_cold(api, receipt, checksum)
        _cold_read(api, *original)
        manifest = json.loads((work / "worker/output/data/datasets" / receipt["dataset_id"] / "manifest.json").read_bytes())
        with (cpu.controller_for((credential, signing), ctl.kube, work, monkeypatch, controller_root=root) as owner,
              connect(credential) as db):
            exported = cpu.request_training_export(owner, api, ctl.kube, db, work, receipt, manifest)
    # The source store is still offline. Reopen the new export outside the writer and its cache.
    export_cache = work / "export-cache"
    assert not export_cache.exists()
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(export_cache))
    with public.live_replica(work / "export-reader", headers) as api:
        cpu.check_training_export(api, exported, manifest)
    return receipt


def _joint_restore(postgres_credentials, empty_postgres_target, controllers, objects, tmp_path, monkeypatch,
                   *, snapshot_store=None):
    from local_platform.cluster_execution.artifact_store.bundles import freeze_inputs
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.migration import artifacts as history, importer
    from local_platform.migration.materialize import materialize
    from local_platform.migration.postgres_backup import backup, restore, resume
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect
    from tests.control_plane.test_archived_native_runs import cancelled_history, check_cancelled_history
    from tests.control_plane.test_media_api import check_recorded_case, recorded_case
    from tests.control_plane import test_postgres_public_domains as public, test_postgres_split as split
    from tests.resources import test_resource_files as resources

    source, offline, files = (tmp_path / p for p in ("original", "offline", "controller"))
    with monkeypatch.context() as local:
        original = _offline_export(source, local)
        recording = recorded_case(source)
        interrupted = cancelled_history(source, recording[1])
    retained = _historical_validation(source)
    db = postgres_credentials[0]
    snapshot = capture(source, offline)
    importer.import_snapshot(db, offline)
    materialize(offline, files)
    importer.activate(db, source_id=snapshot["source_id"], source=source, vault=offline, current_files=files)
    ctl = controllers[0]
    secret, storage = objects
    store = ArtifactStore(ctl.store, storage)
    history.import_snapshot(store, offline)
    history.verify_snapshot(store, offline)
    # A new version at the same key must never substitute for the imported clip.
    run_id, clip, _ = recording
    reference = history.historical_reference(store, "default", snapshot["source_id"], f"runs/{run_id}/episode-0001.mp4")
    member, = store.resolve("default", reference["ref"])["files"]
    assert member["sha256"] == sha256(clip).hexdigest()
    later = storage.client.put_object(Bucket=storage.bucket, Key=member["object_key"], Body=b"x" * len(clip))
    assert later["VersionId"] != member["version_id"]
    payload = freeze_inputs(store, {"dataset/case.json": b'{"i":7}'},
                            {"case": {"$input": "dataset/case.json"}}, storage_mib=1024)
    task = dict(scope="test", run_id="pre-backup", handler="cpu.probe", payload=payload)
    key = {"Idempotency-Key": "request-before-restore"}
    with split.api_role(db, tmp_path / "first-api-db") as api_db:
        headers = public.configure_public(objects, api_db, ctl, tmp_path, monkeypatch)
        monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(tmp_path / "first-cache"))
        with public.live_replica(tmp_path / "first-api", headers) as api:
            assert api.get(original[2]).content == original[3]
            upload = resources.create(api)
            assert resources.put(api, upload).is_success
            route = resources.base(upload)
            assert api.post(route + "/checks").json()["integrity"] == "passed"
            reply = api.post("/api/v2/tasks", headers=key, json=task)
            assert reply.status_code == 202, reply.text
            accepted = reply.json()
            status = accepted["status_url"]
            cancelled = api.post(status + "/cancel", headers={"Idempotency-Key": "cancel"},
                                 json={"expected_revision": accepted["revision"]})
            assert cancelled.json()["status"] == "CANCELLED"
    # The upload was checked on the API replica, never cached on the controller.
    blob = "resources/blobs/" + upload["data"]["files"][0]["sha256"]
    assert not (files / blob).exists()
    freeze_target(db, files)
    assert artifacts.tasks.create(ctl, "fenced").status_code == 503
    with pytest.raises(ValueError, match="Versioned task history"):
        reverse(db, offline, files, tmp_path / "cannot-downgrade")

    vault, recovered = tmp_path / "joint", tmp_path / "recovered"
    replica, disconnect = snapshot_store() if snapshot_store else (None, None)
    saved = backup(db, files, vault, object_credential=secret, recovery_object_credential=replica)
    assert saved["object_revisions"] >= 2 and saved["replica_checked"] is bool(snapshot_store)
    if replica:
        disconnect()
        secret = replica
        monkeypatch.setenv("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE", str(secret))
    for directory in (source, offline, files):
        directory.rename(directory.with_suffix(".disconnected"))
    options = dict(object_credential=secret, recovery_sha256=saved["sha256"])
    if snapshot_store:
        restored = restore_after_interrupt(empty_postgres_target, vault, recovered, options, monkeypatch)
    else:
        restored = restore(empty_postgres_target, vault, recovered, **options)
    assert restored["state"] == "FROZEN" and restored["sha256"] == saved["sha256"]
    assert {path: (recovered / path).read_bytes() for path in retained} == retained
    active = resume(empty_postgres_target, vault, recovered, clients=[ctl.executor.client], **options)
    assert active["state"] == "ACTIVE" and active["recovery_sha256"] == saved["sha256"]
    cache = tmp_path / "empty-cache"
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(cache))
    with split.api_role(empty_postgres_target, tmp_path / "restored-api-db") as (path, _):
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(path))
        _cold_validation(tmp_path / "validation-api", retained, headers, monkeypatch)
        assert not cache.exists()
        reader = tmp_path / "new-api"
        assert not reader.exists()
        assert not (recovered / blob).exists()
        with public.live_replica(reader, headers) as api:
            check_cancelled_history(api, reader, interrupted, clip)
            assert api.get(route + "/content", params={"path": "scene.xml"}).content == resources.XML
            assert api.get(route + "/checks").json()["items"][0]["integrity"] == "passed"
            check_recorded_case(api, *recording)
            _cold_read(api, *original)
            replay = api.post("/api/v2/tasks", headers=key, json=task)
            assert replay.status_code == 202 and replay.json() == accepted
            current = api.get(status).json()
            assert current["status"] == "CANCELLED" and current["revision"] == cancelled.json()["revision"]
            if snapshot_store:
                result = read_write_on_replica(empty_postgres_target, postgres_credentials[1], ctl, recovered,
                                               tmp_path, monkeypatch, headers, original)
            another = api.post("/api/v2/tasks", headers={"Idempotency-Key": "after-restore"},
                               json=dict(task, run_id="after-restore"))
            assert another.status_code == 202 and another.json()["id"] != accepted["id"]
    with connect(empty_postgres_target) as db_after:
        if snapshot_store:
            assert db_after.execute("SELECT status FROM tasks WHERE id=%s AND scope='dataset_import'",
                                    (result["task_id"],)).fetchone() == ("SUCCEEDED",)
        assert db_after.execute("SELECT count(*) FROM tasks").fetchone() == (4 if snapshot_store else 2,)
    assert artifacts.tasks.create(ctl, "still-fenced").status_code == 503
    return saved["object_revisions"]
