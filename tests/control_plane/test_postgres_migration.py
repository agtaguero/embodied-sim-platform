"""Cut over a drained, private legacy store and recover new writes through the public API."""

from __future__ import annotations

from contextlib import closing
import secrets
import sqlite3

from fastapi.testclient import TestClient
import pytest

from tests.control_plane import test_postgres_split as split

api_db = split.api_db


# A real v2 ledger definition removed in c9a5a02c. Keep it in the SQLite
# rollback template and out of the count of tables copied to PostgreSQL.
RETIRED_DDL = """CREATE TABLE robocasa_execution_keys (
    key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, execution_id TEXT NOT NULL)"""


def test_import_preserves_qualification_receipts_and_fences_ordinary_writes(
        postgres_credentials, api_db, tmp_path, monkeypatch):
    from psycopg.errors import ObjectInUse
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import import_snapshot
    from local_platform.migration.snapshot import capture
    from local_platform.models.control import ModelControl
    from local_platform.persistence.postgres import connect

    source, vault = tmp_path / "source", tmp_path / "vault"
    source.mkdir()
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    with TestClient(create_app(source)):
        pass
    models = ModelControl(source, None, None)
    identifier = "0123456789abcdef"
    receipt = ("a" * 64, "b" * 64, identifier, 1)
    with closing(models.db) as db, db:
        models._save("models", {"id": identifier, "status": "REJECTED", "qualification_round": 1})
        db.execute("INSERT INTO qualification_requests VALUES(?,?,?,?)", receipt)
    capture(source, vault)
    owner, _ = postgres_credentials
    import_snapshot(owner, vault)
    insert = """INSERT INTO sim_models.qualification_requests(key_sha256,request_sha256,model_id,qualification_round)
                VALUES(%s,%s,%s,%s)"""
    another = ("c" * 64, *receipt[1:])
    with connect(owner) as admin, connect(api_db[0]) as api:
        assert api.execute("SELECT * FROM sim_models.qualification_requests").fetchall() == [receipt]
        for state in ("IMPORTING", "FROZEN"):
            admin.execute("UPDATE domain_authority SET state=%s WHERE singleton", (state,))
            with pytest.raises(ObjectInUse):
                api.execute(insert, another)
        with pytest.raises(ObjectInUse):
            admin.execute(insert, another)
        assert api.execute("SELECT * FROM sim_models.qualification_requests").fetchall() == [receipt]


@pytest.mark.parametrize("old_template,new_receipt", [(True, True), (True, False), (False, True)])
def test_reverse_requires_a_template_for_populated_qualification_receipts(
        postgres_credentials, tmp_path, monkeypatch, old_template, new_receipt):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.materialize import materialize
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.models.control import ModelControl
    from local_platform.persistence.postgres import connect

    source, vault, files, restored = (tmp_path / name for name in ("source", "vault", "files", "restored"))
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    with TestClient(create_app(source)):
        pass
    model = ModelControl(source, None, None)
    identifier = "0123456789abcdef"
    with closing(model.db) as db, db:
        model._save("models", {"id": identifier, "status": "READY", "qualification_round": 1})
        if old_template:
            db.execute("DROP TABLE qualification_requests")
    credential, _ = postgres_credentials
    snapshot = capture(source, vault)
    import_snapshot(credential, vault)
    materialize(vault, files)
    activate(credential, source_id=snapshot["source_id"], source=source, vault=vault, current_files=files)
    receipt = ("a" * 64, "b" * 64, identifier, 1)
    if new_receipt:
        with connect(credential) as pg:
            pg.execute("INSERT INTO sim_models.qualification_requests VALUES(%s,%s,%s,%s)", receipt)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    from local_platform.persistence.freeze import claim_application_root
    claim_application_root(files).close()
    freeze_target(credential, files)
    if old_template and new_receipt:
        with pytest.raises(ValueError, match="qualification_requests"):
            reverse(credential, vault, files, restored)
        assert not restored.exists()
        with connect(credential) as pg:
            assert pg.execute("SELECT * FROM sim_models.qualification_requests").fetchall() == [receipt]
    else:
        reverse(credential, vault, files, restored)
        with closing(sqlite3.connect(restored / "models.sqlite3")) as db:
            assert db.execute("SELECT count(*) FROM models").fetchone() == (1,)
            if new_receipt:
                assert db.execute("SELECT * FROM qualification_requests").fetchall() == [receipt]


def test_domain_cutover_preserves_model_history_and_recovers_new_writes(postgres_credentials, tmp_path, monkeypatch):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.materialize import materialize
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from tests.models.test_model_registry import descriptor, deployment, passed
    from tests.data_assets.test_dataset_assets_bridge import published
    from tests.resources import test_resource_files as resource_files
    from tests.resources.test_resource_registry import asset, scene
    from local_platform.resources.service import reference

    credential, _ = postgres_credentials
    source, vault, files, recovered = (tmp_path / name for name in ("source", "vault", "files", "recovered"))
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    monkeypatch.delenv("SIM_PLATFORM_CLUSTER_CONFIG", raising=False)
    token = secrets.token_hex(24)
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    headers = {"Authorization": "Bearer " + token}
    app = create_app(source)
    families = "/api/model-registry/families"
    with TestClient(app, headers=headers) as legacy:
        family = legacy.post(families, json={"name": "迁移 / source"})
        assert family.is_success, family.text
        key = family.json()["id"]
        version = legacy.post(
            f"{families}/{key}/versions",
            json={"name": "Scoped synthetic release", "expected_revision": 1, "descriptor": descriptor()},
        )
        assert version.is_success, version.text
        version_id = version.json()["id"]
        deploy = deployment(app.state.model_registry, version.json())
        validation = passed(app.state.model_registry, version.json(), deploy)
        dataset = published(app.state.generation, imported=True)
        binding = app.state.dataset_assets.ensure_published(dataset)
        first = legacy.post("/api/resources", json=asset("Migration Étude")).json()
        scene_version = legacy.post("/api/resources", json=scene(reference(first))).json()
        asset_url = "/api/data-asset-versions/" + binding["version_id"]
        resource_url = "/api/resources/{resource_id}/versions/{version_id}".format(**scene_version)
        asset_before = legacy.get(asset_url).json()
        resource_before = legacy.get(resource_url).json()
        with pytest.raises((RuntimeError, BlockingIOError)):
            capture(source, vault)
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute(RETIRED_DDL)
    manifest = capture(source, vault)
    with pytest.raises(RuntimeError, match="frozen"):
        create_app(source)
    result = import_snapshot(credential, vault)
    assert result["retained_empty_tables"] == ["runs.robocasa_execution_keys"]
    assert result["verified_tables"] == sum(len(db["tables"]) for db in manifest["databases"].values()) - 1
    assert result == import_snapshot(credential, vault)
    assert result["readback"]["managed_model_versions"] == 1
    assert result["readback"]["episodes"] == result["readback"]["datasets"] == 1
    assert result["readback"]["resource_versions"] >= 2
    assert result["readback"]["data_asset_versions"] >= 1
    materialize(vault, files)
    activate(credential, source_id=manifest["source_id"], source=source, vault=vault, current_files=files)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    with pytest.raises(RuntimeError, match="Hydrate"):
        create_app(tmp_path / "unbound")
    volume = tmp_path / "external-blobs"
    monkeypatch.setenv("SIM_PLATFORM_RESOURCE_BLOBS", str(volume))
    with TestClient(create_app(files), headers=headers) as active:
        assert active.get(resource_url).json() == resource_before
        current_asset = active.get(asset_url)
        assert (
            current_asset.is_success and current_asset.json()["descriptor_sha256"] == asset_before["descriptor_sha256"]
        )
        assert active.get("/api/datasets/" + dataset["id"]).json()["sha256"] == dataset["sha256"]
        assert active.app.state.model_registry.latest_validation(version_id)["id"] == validation["id"]
        updated = active.post("/api/resources", json=asset("Published on PostgreSQL"))
        assert updated.status_code == 201, updated.text
        upload = resource_files.create(active)
        assert resource_files.put(active, upload).is_success
        route = resource_files.base(upload)
        assert active.post(route + "/checks").json()["integrity"] == "passed"
        saved = active.get(f"/api/model-registry/versions/{version_id}")
        assert saved.is_success and saved.json()["content_sha256"] == version.json()["content_sha256"]
        added = active.post(families, json={"name": "after cutover"})
        assert added.is_success, added.text
        new_id = added.json()["id"]
    assert not (files / "model-registry.sqlite3").exists()
    with TestClient(create_app(files), headers=headers) as restarted:
        assert (
            restarted.get("/api/resources/" + updated.json()["resource_id"]).json()["version_id"]
            == updated.json()["version_id"]
        )
        history = restarted.get(families)
        assert history.is_success and {key, new_id} <= {row["id"] for row in history.json()["items"]}
    freeze_target(credential, files)
    unused = tmp_path / "unused"
    materialize(vault, unused)
    with pytest.raises(ValueError, match="another database authority"):
        reverse(credential, vault, unused, recovered)
    assert not recovered.exists()
    # The external upload postdates the vault. Its successful check in the
    # frozen database requires the bytes at the restored storage path.
    with pytest.raises(ValueError, match="resources/blobs"):
        reverse(credential, vault, files, recovered)
    assert not recovered.exists()
    checksum = upload["data"]["files"][0]["sha256"]
    blob = files / "resources/blobs" / checksum
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes((volume / checksum).read_bytes())
    report = reverse(credential, vault, files, recovered)
    assert report["verified_tables"] == result["verified_tables"]
    assert report["retained_empty_tables"] == result["retained_empty_tables"]
    with closing(sqlite3.connect(recovered / "platform.sqlite3")) as db:
        assert db.execute("SELECT * FROM robocasa_execution_keys").fetchall() == []
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    monkeypatch.delenv("SIM_PLATFORM_RESOURCE_BLOBS")
    with TestClient(create_app(recovered), headers=headers) as restored:
        assert restored.get(route + "/content", params={"path": "scene.xml"}).content == resource_files.XML
        assert restored.get(route + "/checks").json()["items"][0]["integrity"] == "passed"
        assert (
            restored.get(f"/api/model-registry/versions/{version_id}").json()["content_sha256"]
            == version.json()["content_sha256"]
        )
        assert {key, new_id} <= {item["id"] for item in restored.get(families).json()["items"]}
    with closing(sqlite3.connect(source / "model-registry.sqlite3")) as original:
        assert original.execute("SELECT count(*) FROM families WHERE id=?", (new_id,)).fetchone()[0] == 0


from tests.native_execution import test_maniskill_native_service as maniskill

maniskill_service = maniskill.fixture


def test_native_execution_stream_attempt_and_metrics_survive_cutover(
    maniskill_service, postgres_credentials, tmp_path, monkeypatch
):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.materialize import materialize
    from local_platform.migration.snapshot import capture
    from tests.native_execution.test_execution_http_contracts import check_execution

    credential, _ = postgres_credentials
    manager, _, _, _, plan, _, _, client = maniskill_service
    maniskill.fake_execution(maniskill_service, monkeypatch)
    route = "/api/maniskill-executions"
    check_execution(manager, client, route, {"plan_id": plan["id"]}, {"success_once": 1.0, "success_at_end": 0.0})
    identity = manager.store.db.execute("SELECT execution_id,stream_id,run_id FROM maniskill_stream_runs").fetchone()
    execution_id, stream_id, run_id = identity
    attempt_url = f"{route}/{execution_id}/streams/{stream_id}/attempts/{run_id}"
    original_result = client.get(attempt_url).json()["result"]
    manager.compute_lock.close()
    vault, files = tmp_path / "native-vault", tmp_path / "native-files"
    source = capture(manager.directory, vault)
    report = import_snapshot(credential, vault)
    assert report["readback"]["native_result_records"] == report["readback"]["native_executions"] == 1
    materialize(vault, files)
    activate(credential, source_id=source["source_id"], source=manager.directory, vault=vault, current_files=files)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    token = secrets.token_hex(32)
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    with TestClient(create_app(files), headers={"Authorization": "Bearer " + token}) as migrated:
        assert migrated.get(f"/api/runs/{run_id}").json()["id"] == run_id
        response = migrated.get(attempt_url)
        assert response.is_success, response.text
        attempt = response.json()
        assert (attempt["execution_id"], attempt["stream_id"], attempt["run_id"]) == tuple(identity)
        assert attempt["result"] == original_result
        assert migrated.get(f"/api/runs/{run_id}/logs").json()["lines"]


from tests.cluster_execution import test_postgres_tasks as remote_tasks

controllers = remote_tasks.controllers
base_rig = remote_tasks.base_rig


@pytest.mark.parametrize("prior", ["task", "upload", "work"])
def test_new_business_domains_require_an_unused_remote_ledger(postgres_credentials, controllers, tmp_path, prior):
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect

    source, vault = tmp_path / "source", tmp_path / "vault"
    source.mkdir()
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    capture(source, vault)
    credential = postgres_credentials[0]
    if prior == "task":
        task = remote_tasks.create(controllers[0], "prior-task").json()["task_id"]
    elif prior == "upload":
        upload = ArtifactStore(controllers[0].store, None).open_upload("default", "team", "prior-upload", [])
    else:
        with connect(credential) as db:
            work = db.execute("""INSERT INTO business_work(
                project_id,lane,source_id,round,state,queue_deadline_at,charged)
                VALUES('default','run','prior',1,'EXPIRED',clock_timestamp(),false) RETURNING id""").fetchone()[0]
    with pytest.raises(RuntimeError, match="existing remote work"):
        activate(credential, empty=True)
    with pytest.raises(RuntimeError, match="existing remote work"):
        import_snapshot(credential, vault)
    with connect(credential) as db:
        assert db.execute("SELECT state,source_id,snapshot_sha256 FROM domain_authority").fetchone() == (
            "EMPTY", None, None
        )
        if prior == "task":
            assert db.execute("SELECT id::text FROM tasks").fetchall() == [(task,)]
        elif prior == "upload":
            assert db.execute("SELECT id::text FROM artifact_uploads").fetchall() == [(upload["upload_id"],)]
        else:
            assert db.execute("SELECT id,state FROM business_work").fetchall() == [(work, "EXPIRED")]
            assert db.execute("SELECT work_id,state FROM business_events").fetchall() == [(work, "EXPIRED")]


def test_expired_plan_without_worker_tasks_requires_joint_restore(postgres_credentials, empty_postgres_target, tmp_path):
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.materialize import materialize
    from local_platform.migration.postgres_backup import backup, restore
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect

    credential = postgres_credentials[0]
    source, vault, files, out = (tmp_path / k for k in ("source", "vault", "files", "legacy"))
    source.mkdir()
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    snapshot = capture(source, vault)
    import_snapshot(credential, vault)
    materialize(vault, files)
    activate(credential, source_id=snapshot["source_id"], source=source, vault=vault, current_files=files)
    with connect(credential) as db:
        db.execute("""INSERT INTO resource_plan_checks(id,request_key,request_sha,request,target_sha)
                      VALUES('check','before-dispatch',%s,'{}',%s)""", ("a" * 64, "b" * 64))
        work = db.execute("""UPDATE business_work SET queue_deadline_at=clock_timestamp()-interval '1s'
                             WHERE lane='resource-plan' AND source_id='check' RETURNING id""").fetchone()[0]
        assert db.execute("SELECT expire_business_source(%s)", (work,)).fetchone() == (True,)
        assert db.execute("SELECT 1 FROM tasks").fetchone() is None
        events = db.execute("SELECT revision,state FROM business_events WHERE work_id=%s ORDER BY revision",
                            (work,)).fetchall()
        assert events[0][1] == "QUEUED" and events[-1][1] == "EXPIRED"
    freeze_target(credential, files)
    with pytest.raises(ValueError, match="business.*PostgreSQL"):
        reverse(credential, vault, files, out)
    assert not out.exists()
    archive = tmp_path / "joint"
    backup(credential, files, archive)
    restore(empty_postgres_target, archive, tmp_path / "recovered")
    with connect(empty_postgres_target) as db:
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
        assert db.execute("SELECT request_key,phase FROM resource_plan_checks").fetchall() == [
            ("before-dispatch", "EXPIRED")
        ]
        assert db.execute("SELECT revision,state FROM business_events WHERE work_id=%s ORDER BY revision",
                          (work,)).fetchall() == events


def test_frozen_forward_restore_retains_post_cutover_task_receipts_and_artifacts(
    postgres_credentials, empty_postgres_target, controllers, tmp_path, monkeypatch
):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import activate, import_snapshot
    from local_platform.migration.materialize import materialize
    from local_platform.migration.postgres_backup import backup, restore, resume, tool_environment
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect
    from tests.resources import test_resource_files as resources

    credential, _ = postgres_credentials
    source, vault, files = (tmp_path / name for name in ("seed", "vault", "active-files"))
    monkeypatch.setenv("SIM_PLATFORM_WORKER_TOKEN", secrets.token_hex(24))
    with connect(credential) as db, monkeypatch.context() as isolated:
        isolated.setenv("PGPASSWORD", secrets.token_hex(24))
        with tool_environment(db) as env:
            assert "SIM_PLATFORM_WORKER_TOKEN" not in env and "PGPASSWORD" not in env
            assert env["PGSERVICE"] and env["PGSERVICEFILE"]
            import psycopg
            isolated.delenv("PGPASSWORD")
            isolated.setenv("PGSERVICEFILE", env["PGSERVICEFILE"])
            isolated.setenv("PGDATABASE", "unexpected_default")
            with psycopg.connect(service=env["PGSERVICE"]) as client:
                assert client.info.dbname == db.info.dbname and client.info.port == db.info.port
    with TestClient(create_app(source)):
        pass
    manifest = capture(source, vault)
    import_snapshot(credential, vault)
    materialize(vault, files)
    activate(credential, source_id=manifest["source_id"], source=source, vault=vault, current_files=files)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    token = secrets.token_hex(24)
    headers = {"Authorization": "Bearer " + token}
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    external = tmp_path / "external-blobs"
    monkeypatch.setenv("SIM_PLATFORM_RESOURCE_BLOBS", str(external))
    with TestClient(create_app(files), headers=headers) as current:
        model = current.post("/api/model-registry/families", json={"name": "Recovered after new admission"})
        assert model.status_code == 201
        family_id = model.json()["id"]
        upload = resources.create(current)
        assert resources.put(current, upload).is_success
        route = resources.base(upload)
        assert current.post(route + "/checks").json()["integrity"] == "passed"
        with pytest.raises((BlockingIOError, RuntimeError)):
            freeze_target(credential, files)
    monkeypatch.delenv("SIM_PLATFORM_RESOURCE_BLOBS")
    ctl = controllers[0]
    submitted = remote_tasks.create(ctl, "forward-restore")
    assert submitted.status_code == 202, submitted.text
    task = submitted.json()
    with pytest.raises(RuntimeError, match="Drain"):
        freeze_target(credential, files)
    terminal = remote_tasks.cancel(ctl, task, "cancel-before-backup").json()
    assert terminal["status"] == "CANCELLED"
    artifact = files / "runs" / "test-result" / "summary.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'{"after_cutover":true}\n')
    freeze_target(credential, files)
    assert remote_tasks.create(ctl, "frozen-new").status_code == 503
    with pytest.raises(ValueError, match="Versioned task history"):
        reverse(credential, vault, files, tmp_path / "cannot-represent")
    archive = tmp_path / "pg-backup"
    # The task requires joint recovery, including the upload on the external volume.
    with pytest.raises(ValueError, match="resources/blobs"):
        backup(credential, files, archive)
    assert not archive.exists()
    checksum = upload["data"]["files"][0]["sha256"]
    blob = files / "resources/blobs" / checksum
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"x" * len(resources.XML))
    with pytest.raises(ValueError, match="resources/blobs"):
        backup(credential, files, archive)
    assert not archive.exists()
    blob.write_bytes((external / checksum).read_bytes())
    metadata = backup(credential, files, archive)
    recovered = tmp_path / "recovered-files"
    check = restore(empty_postgres_target, archive, recovered, recovery_sha256=metadata["sha256"])
    assert check["state"] == "FROZEN" and check["sha256"] == metadata["sha256"]
    assert (recovered / artifact.relative_to(files)).read_bytes() == artifact.read_bytes()
    with connect(empty_postgres_target) as db:
        row = db.execute("SELECT id::text,status,revision FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert row == (task["id"], terminal["status"], terminal["revision"])
        assert db.execute("SELECT count(*) FROM task_events WHERE task_id=%s", (task["id"],)).fetchone()[0] >= 2
    kube = ctl.kube
    orphan = kube.save(
        "pods",
        {
            "metadata": {
                "name": "orphan-absent-from-backup",
                "namespace": "tests",
                "labels": {"execution.sim-platform.io/attempt": "orphan-example"},
            }
        },
    )
    with pytest.raises(RuntimeError, match="requires reconciliation"):
        resume(empty_postgres_target, archive, recovered, clients=[ctl.executor.client])
    del kube.objects["pods"][orphan["metadata"]["name"]]
    marker = recovered / "migration-file-source.json"
    held = marker.with_suffix(".held")
    marker.rename(held)
    with pytest.raises(ValueError, match="migration source"):
        resume(empty_postgres_target, archive, recovered, clients=[ctl.executor.client])
    with connect(empty_postgres_target) as db:
        assert db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone() == ("FROZEN",)
    held.rename(marker)
    with pytest.raises(ValueError, match="selected recovery point"):
        resume(empty_postgres_target, archive, recovered, clients=[ctl.executor.client], recovery_sha256="f" * 64)
    result = resume(empty_postgres_target, archive, recovered, clients=[ctl.executor.client], recovery_sha256=metadata["sha256"])
    assert result["state"] == "ACTIVE" and result["recovery_sha256"] == metadata["sha256"]
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(empty_postgres_target))
    with TestClient(create_app(recovered), headers=headers) as active:
        assert active.get(route + "/content", params={"path": "scene.xml"}).content == resources.XML
        assert active.get(route + "/checks").json()["items"][0]["integrity"] == "passed"
        assert family_id in {r["id"] for r in active.get("/api/model-registry/families").json()["items"]}
    damaged = archive / "control.dump"
    with damaged.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="backup bytes"):
        restore(empty_postgres_target, archive, tmp_path / "damaged")


from tests.generation import test_generation_service as generation_tests

original_generation = generation_tests.setup


@pytest.fixture
def postgres_generation(request, postgres_credentials, monkeypatch):
    from local_platform.migration.importer import activate

    activate(postgres_credentials[0], empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    return request.getfixturevalue("original_generation")


def test_generation_http_plan_job_receipt_and_logs_use_postgres(postgres_generation, postgres_credentials):
    from local_platform.persistence.postgres import connect

    generation_tests.test_generation_http_replay_is_scoped_to_operation_and_plan(postgres_generation)
    service, _, _ = postgres_generation
    assert not list((service.root / "jobs").glob("*.json"))
    assert not list((service.root / "keys").glob("*.json"))
    with connect(postgres_credentials[0]) as db:
        count = db.execute("SELECT count(*) FROM domain_documents WHERE namespace='jobs'").fetchone()[0]
        assert count == len(service.list_jobs()["items"]) == 1


def test_generation_log_tail_uses_postgres(postgres_generation):
    generation_tests.test_generation_log_tail_preserves_forward_cursor(postgres_generation)


def test_interrupted_import_reuses_checked_progress_and_rejects_tampered_files(
    tmp_path, postgres_credentials, monkeypatch
):
    from local_platform.migration import importer
    from local_platform.migration.files import object_path
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect
    from local_platform.runs.repository import Store

    root, vault = tmp_path / "old", tmp_path / "vault"
    store = Store(root)
    store.db.close()
    artifact = root / "runs" / "example" / "result.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'{"complete":true}\n')
    manifest = capture(root, vault)
    original = importer.import_table
    with monkeypatch.context() as ctx:

        def interrupted(*args):
            original(*args)
            raise RuntimeError("injected interruption after commit")

        ctx.setattr(importer, "import_table", interrupted)
        with pytest.raises(RuntimeError, match="injected interruption"):
            importer.import_snapshot(postgres_credentials[0], vault)
    with connect(postgres_credentials[0]) as db:
        assert db.execute("SELECT state FROM domain_authority").fetchone()[0] == "IMPORTING"
        assert db.execute("SELECT count(*) FROM migration_progress").fetchone()[0] == 1
    with pytest.raises(RuntimeError, match="verified source"):
        importer.activate(postgres_credentials[0], source_id=manifest["source_id"])
    checked = importer.import_snapshot(postgres_credentials[0], vault)
    assert checked == importer.import_snapshot(postgres_credentials[0], vault)
    blob = object_path(vault, manifest["files"][0]["sha256"])
    blob.write_bytes(b"changed")
    with pytest.raises(ValueError, match="object bytes"):
        importer.import_snapshot(postgres_credentials[0], vault)


def test_activation_rechecks_hydrated_bytes_under_the_verified_authority(tmp_path, postgres_credentials):
    from local_platform.migration import importer, materialize
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.postgres import connect
    from local_platform.runs.repository import Store

    credential, _ = postgres_credentials
    root, vault, current = (tmp_path / p for p in ("legacy", "snapshot", "restored"))
    Store(root).db.close()
    artifact = root / "runs/example/result.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'{"run":1}')
    manifest = capture(root, vault)
    importer.import_snapshot(credential, vault)
    materialize.materialize(vault, current)
    request = dict(source=root, vault=vault, current_files=current, source_id=manifest["source_id"])
    member = current / artifact.relative_to(root)
    member.write_bytes(b'{"run":2}')
    with pytest.raises(ValueError, match="hydrated artifact"):
        importer.activate(credential, **request)
    with connect(credential) as db:
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("VERIFIED",)
    assert not (current / "migration-handoff.json").exists()
    member.write_bytes(artifact.read_bytes())
    importer.activate(credential, **request)
    with connect(credential) as db:
        assert db.execute("SELECT state FROM domain_authority").fetchone() == ("ACTIVE",)


@pytest.mark.parametrize("recovered", [False, True])
def test_retired_attempt_is_readable_but_cannot_issue_a_new_worker_token(
    tmp_path, postgres_credentials, base_rig, monkeypatch, recovered
):
    from local_platform.app.factory import create_app
    from local_platform.cluster_execution.store import AttemptStore
    from local_platform.cluster_execution.models import AttemptFenced, AttemptConflict
    from local_platform.migration.importer import import_snapshot, activate
    from local_platform.migration.materialize import materialize
    from local_platform.migration.snapshot import capture
    from local_platform.runs.repository import Store

    credential, _ = postgres_credentials
    root, vault, files = (tmp_path / p for p in ("old-cluster", "vault", "files"))
    Store(root).db.close()
    request = base_rig.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=base_rig.profile.id)
    with closing(AttemptStore(root)) as old:
        attempt = old.create(scope="migration", run_id="old-run", namespace="tests", request=request)
        old_token = old.worker_token(attempt["attempt_id"])
        with pytest.raises((BlockingIOError, RuntimeError)):
            capture(root, vault)
        retired = old.cancel(attempt["attempt_id"])
        assert retired["cleanup_complete"] and retired["objects_cleaned"]
    source = capture(root, vault)
    assert old_token.encode() not in (vault / "cluster-history.jsonl").read_bytes()
    current = source
    if recovered:
        from local_platform.migration.history import preserve

        root = tmp_path / "recovered"
        Store(root).db.close()
        assert preserve(vault, root, source)
        next_vault = tmp_path / "recovered-vault"
        current = capture(root, next_vault, history_from=(vault, source["sha256"]))
        assert current["source_id"] != source["source_id"]
        vault = next_vault
    assert import_snapshot(credential, vault)["historical_rows"] >= 1
    materialize(vault, files)
    activate(credential, source_id=current["source_id"], source=root, vault=vault, current_files=files)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    token = secrets.token_hex(24)
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    with TestClient(create_app(files), headers={"Authorization": "Bearer " + token}) as client:
        saved = client.get("/api/cluster-execution/attempts/" + attempt["attempt_id"])
        assert saved.is_success, saved.text
        assert saved.json()["historical_source_id"] == source["source_id"]
        assert saved.json()["fencing_token"] == attempt["fencing_token"]
    with closing(AttemptStore.from_environment(files, startup_seconds=300)) as active:
        replay = active.create(scope="migration", run_id="old-run", namespace="tests", request=request)
        assert replay["attempt_id"] == attempt["attempt_id"] and replay["cleanup_complete"]
        with pytest.raises(KeyError):
            active.worker_token(attempt["attempt_id"])
        with pytest.raises((AttemptConflict, AttemptFenced)):
            active.create(scope="migration", run_id="old-run", namespace="tests", request=request, retry=True)
        new = active.create(scope="migration", run_id="new-run", namespace="tests", request=request)
        assert new["fencing_token"] > attempt["fencing_token"]


def test_abort_before_initial_import_preserves_the_empty_database(tmp_path, postgres_credentials):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import abort_before_activation, activate, import_snapshot
    from local_platform.migration.snapshot import capture

    root, vault = tmp_path / "initial", tmp_path / "original"
    with TestClient(create_app(root)):
        pass
    manifest = capture(root, vault)
    db = postgres_credentials[0]
    assert abort_before_activation(db, root, vault, unimported=True)["target_state"] == "EMPTY"
    with TestClient(create_app(root)) as original:
        assert original.get("/api/auth/session").is_success
    fresh = tmp_path / "new"
    new = capture(root, fresh)
    assert new["source_id"] != manifest["source_id"]
    import_snapshot(db, fresh)
    with pytest.raises(RuntimeError, match="verified source"):
        activate(db, source_id=manifest["source_id"])


def test_abort_before_activation_reopens_only_the_original_source(tmp_path, postgres_credentials):
    from local_platform.app.factory import create_app
    from local_platform.migration.importer import abort_before_activation, activate, import_snapshot
    from local_platform.migration.snapshot import capture

    root, vault = tmp_path / "old", tmp_path / "vault"
    with TestClient(create_app(root)):
        pass
    manifest = capture(root, vault)
    import_snapshot(postgres_credentials[0], vault)
    first = abort_before_activation(postgres_credentials[0], root, vault)
    assert first == abort_before_activation(postgres_credentials[0], root, vault)
    with TestClient(create_app(root)) as original:
        assert original.get("/api/auth/session").is_success
    with pytest.raises(RuntimeError, match="verified source"):
        activate(postgres_credentials[0], source_id=manifest["source_id"])


def test_snapshot_propagates_unreadable_recording_and_recovers_on_retry(tmp_path, monkeypatch):
    import os
    from local_platform.migration.files import hydrate
    from local_platform.migration.snapshot import capture, verify_snapshot
    from local_platform.runs.repository import Store

    source, vault, restored = (tmp_path / name for name in ("source", "vault", "restored"))
    Store(source).db.close()
    directory = source / "runs" / "finished"
    directory.mkdir(parents=True)
    (directory / "recording.mp4").write_bytes(b"original recording")
    (source / "runs" / "readable.log").write_bytes(b"complete")
    scandir = os.scandir

    def denied(path):
        if path == str(directory) or path == directory:
            raise PermissionError(13, "Permission denied", str(directory))
        return scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", denied)
        with pytest.raises(PermissionError, match="finished"):
            capture(source, vault)
    assert not (vault / "snapshot.json").exists()
    manifest = capture(source, vault)
    verify_snapshot(vault, manifest)
    hydrate(vault, restored, manifest["files"])
    assert (restored / "runs" / "finished" / "recording.mp4").read_bytes() == b"original recording"


def test_only_mount_recovery_directory_is_excluded_from_snapshot(tmp_path, monkeypatch):
    from pathlib import Path
    from local_platform.migration.files import walk_sources

    root = tmp_path / "runs"
    paths = [root / "lost+found" / "recovered", root / "task" / "lost+found" / "record"]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"record")
    monkeypatch.setattr(Path, "is_mount", lambda path: path == root)
    assert [path for path, _ in walk_sources(tmp_path)] == paths[1:]
    monkeypatch.setattr(Path, "is_mount", lambda path: False)
    assert {path for path, _ in walk_sources(tmp_path)} == set(paths)


@pytest.fixture
def retired_template(tmp_path):
    from local_platform.migration.snapshot import database_snapshot

    with closing(sqlite3.connect(tmp_path / "platform.sqlite3")) as db:
        db.execute(RETIRED_DDL)
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    record = database_snapshot(tmp_path, vault, "runs", "platform.sqlite3")
    with closing(sqlite3.connect(vault / record["snapshot"])) as db:
        yield db, record


def test_retired_table_survives_with_its_sealed_empty_digest(retired_template):
    from unittest.mock import Mock
    from local_platform.migration.tables import domain_tables, measure, verify_retained_tables

    db, record = retired_template
    target = Mock()
    target.execute.return_value.fetchone.return_value = (True,)
    assert record["tables"] == {"robocasa_execution_keys": measure(())}
    tables, retained = domain_tables(db, target, "sim_runs", snapshot=record)
    assert not tables and retained == ["robocasa_execution_keys"]
    assert target.execute.call_args.args[1] == ("sim_runs", "robocasa_execution_keys")
    db.executescript("""
        CREATE TEMP TABLE restored (id TEXT PRIMARY KEY);
        CREATE TEMP TRIGGER on_restore AFTER INSERT ON restored
        BEGIN INSERT INTO robocasa_execution_keys VALUES (NEW.id, 'digest', 'execution'); END;
        INSERT INTO restored VALUES ('id');
    """)
    with pytest.raises(ValueError, match="contains data"):
        domain_tables(db, target, "sim_runs", snapshot=record)
    with pytest.raises(ValueError, match="contains data"):
        verify_retained_tables(db, retained)


@pytest.mark.parametrize("change", ["unlisted", "extra", "count", "digest", "definition"])
def test_retired_table_rejects_unverified_inventory(retired_template, change):
    from unittest.mock import Mock
    from local_platform.migration.tables import domain_tables

    db, record = retired_template
    target = Mock()
    target.execute.return_value.fetchone.return_value = (True,)
    entry = record["tables"]["robocasa_execution_keys"]
    if change == "unlisted":
        record["tables"].clear()
    elif change == "extra":
        record["tables"]["unknown"] = entry
    elif change == "count":
        entry["count"] = 1
    elif change == "digest":
        entry["sha256"] = "a" * 64
    else:
        db.execute("ALTER TABLE robocasa_execution_keys ADD COLUMN payload TEXT")
    with pytest.raises(ValueError, match="inventory|retired table"):
        domain_tables(db, target, "sim_runs", snapshot=record)


@pytest.mark.parametrize("change", ["unknown", "active", "other-domain", "no-snapshot", "target-exists"])
def test_no_exception_for_unregistered_or_existing_tables(retired_template, change):
    from unittest.mock import Mock
    from local_platform.migration.tables import domain_tables

    db, record = retired_template
    target = Mock()
    target.execute.return_value.fetchone.return_value = (change != "target-exists",)
    target.execute.return_value.fetchall.return_value = []
    schema = "sim_resources" if change == "other-domain" else "sim_runs"
    if change in {"unknown", "active"}:
        name = "robocasa_other" if change == "unknown" else "robocasa_serial_execution_keys"
        db.execute("ALTER TABLE robocasa_execution_keys RENAME TO " + name)
        record["tables"][name] = record["tables"].pop("robocasa_execution_keys")
    with pytest.raises(ValueError, match="No versioned domain table"):
        domain_tables(db, target, schema, snapshot=None if change == "no-snapshot" else record)
