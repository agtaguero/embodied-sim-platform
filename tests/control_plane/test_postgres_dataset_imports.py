from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
import hashlib
import json
import secrets
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from local_platform.app.split_api import create_api
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_artifacts as artifacts
from tests.control_plane import test_postgres_split as split

objects = artifacts.objects
api_db = split.api_db
base_rig = split.base_rig


@pytest.mark.parametrize("inspection", ["legacy", "shared", "separate"])
def test_import_zip_receipt_is_atomic_and_replayable_across_public_replicas(
        api_db, base_rig, objects, postgres_credentials, monkeypatch, tmp_path, inspection):
    activate(postgres_credentials[0], empty=True)
    config, path = split.split_config(base_rig, tmp_path)
    handlers = ("cli.dataset_transfer", "dataset.preview", "dataset.inspect")
    profile = replace(base_rig.profile, handlers=handlers if inspection == "legacy" else (*handlers, "dataset.import_inspected"))
    inspector = replace(profile, id="separate-inspection", handlers=("dataset.inspect",)) if inspection == "separate" else profile
    config = replace(config, profiles={profile.id: profile, inspector.id: inspector},
                     routes={"dataset_import": profile.id, "dataset_inspection": inspector.id},
                     artifact_backend="s3", volumes=(), controller_input_root=None, controller_output_root=None)
    doc = asdict(config)
    path.write_text(json.dumps({**doc, "schema": "sim-platform-cluster.v1", "profiles": list(doc["profiles"].values())}))
    token = secrets.token_hex(32)
    for key, value in {"SIM_PLATFORM_AUTH_TOKEN": token, "SIM_PLATFORM_CLUSTER_CONFIG": path,
                       "SIM_PLATFORM_DOMAIN_BACKEND": "postgresql", "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
                       "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": objects[0], "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1"}.items():
        monkeypatch.setenv(key, str(value))
    headers = {"Prefer": "respond-async", "Idempotency-Key": "one-import", "Content-Type": "application/zip",
               "Authorization": "Bearer " + token}
    # Admission seals the exact upload. ZIP decoding is a separately scheduled CPU operation.
    archive = b"one registered input"
    with ExitStack() as stack:
        clients = []
        for replica in ("a", "b"):
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / replica))
            clients.append(stack.enter_context(TestClient(create_api(), raise_server_exceptions=False)))

        def capacity(client):
            response = client.get("/api/execution-capacity", headers=headers)
            assert response.status_code == 200
            value = response.json()
            return value["status"], value["accepting"], value.get("pause_reason")

        if inspection == "shared":
            assert capacity(clients[0]) == ("ready", True, None)
            volume = uuid4()
            with connect(postgres_credentials[0]) as db:
                db.execute("""INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds)
                    VALUES(%s,100,200,120)""", (volume,))
            assert capacity(clients[1]) == ("paused", False, "STORAGE_ADMISSION_PAUSED")
            paused = clients[0].post("/api/datasets/import", headers=headers, content=archive)
            assert paused.status_code == 503 and paused.json()["detail"] == "STORAGE_ADMISSION_PAUSED"
            with connect(postgres_credentials[0]) as db:
                for table in ("tasks", "artifact_uploads", "input_reservations", "dataset_import_requests"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
                db.execute("SELECT report_workstation_storage(%s,300)", (volume,))
            assert capacity(clients[0]) == ("ready", True, None)
        with ThreadPoolExecutor(2) as pool:
            posts = [pool.submit(client.post, "/api/datasets/import", headers=headers, content=archive) for client in clients]
            receipts = [post.result(timeout=15) for post in posts]
        assert [r.status_code for r in receipts] == [202, 202]
        first = receipts[0].json()
        assert first == receipts[1].json() and first["status"] == "QUEUED"
        assert clients[1].get(receipts[0].headers["Location"], headers=headers).json() == first
        assert clients[1].post("/api/datasets/import", headers=headers, content=b"changed").status_code == 409
        assert clients[0].get("/api/dataset-imports/import-unknown", headers=headers).status_code == 404
        with connect(postgres_credentials[0]) as db:
            assert db.execute("SELECT task_id::text,archive_sha256 FROM dataset_import_requests").fetchall() == [
                (first["task_id"], hashlib.sha256(archive).hexdigest())]
            assert db.execute("SELECT count(*) FROM tasks WHERE scope='dataset_import'").fetchone() == (1,)
            frozen = json.loads(db.execute("SELECT spec FROM tasks WHERE id=%s", (first["task_id"],)).fetchone()[0])
            request = frozen["payload"]["invocation"]["request"]
            assert request["import_id"] == first["id"] and request["initial_preview"]
            if inspection == "shared":
                from local_platform.data_assets.dataset_inspection import code_identity

                assert frozen["handler"] == "dataset.import_inspected" and request["inspection_sha256"] == code_identity()
            else:
                assert frozen["handler"] == "cli.dataset_transfer" and "inspection_sha256" not in request
            assert db.execute("SELECT count(*) FROM input_reservations").fetchone() == (0,)
            assert db.execute("SELECT has_column_privilege(%s,'dataset_import_requests','dataset_id','UPDATE')",
                              (api_db[1],)).fetchone() == (False,)

        assert first["task_status"] == "QUEUED" and first["task_action"] == "cancel"
        task = "/api/v2/tasks/" + first["task_id"]
        cancel = {"Authorization": headers["Authorization"], "Idempotency-Key": "cancel-import"}
        queued_revision = {"expected_revision": first["task_revision"]}
        stopped = clients[0].post(task + "/cancel", headers=cancel, json=queued_revision)
        assert stopped.status_code == 202 and stopped.json()["status"] == "CANCELLED"
        assert clients[1].post(task + "/cancel", headers=cancel, json=queued_revision).json() == stopped.json()
        failed = clients[1].get(first["status_url"], headers=headers).json()
        assert failed["status"] == "FAILED" and failed["task_status"] == "CANCELLED"
        assert failed["task_revision"] == stopped.json()["revision"] and failed["task_action"] == "retry"
        assert not failed["cleanup_pending"]
        retry = {**cancel, "Idempotency-Key": "retry-import"}
        assert clients[0].post(task + "/retry", headers=retry, json=queued_revision).status_code == 409
        revision = {"expected_revision": failed["task_revision"]}
        resumed = clients[1].post(task + "/retry", headers=retry, json=revision)
        assert resumed.status_code == 202 and resumed.json()["status"] == "QUEUED"
        assert clients[0].post(task + "/retry", headers=retry, json=revision).json() == resumed.json()
        active = clients[0].get(first["status_url"], headers=headers).json()
        assert active["task_action"] == "cancel" and active["task_revision"] > failed["task_revision"]
        assert active["task_id"] == first["task_id"] and active["id"] == first["id"]


def test_import_can_publish_after_replica_cache_repair(postgres_credentials, tmp_path):
    from local_platform.cluster_execution.artifact_store.cache import entry_size
    from local_platform.execution_errors import ReplicaCacheStateError
    from local_platform.generation_control.import_requests import DatasetImports

    slot = tmp_path / "cache-entry"
    slot.mkdir()
    (slot / "size").write_text("-1")
    attempt = {"attempt_id":"original-attempt", "fencing_token":1}
    with connect(postgres_credentials[0]) as db:
        # Temporary SQL tables allow testing the publisher at the point after a worker
        # result was sealed. The worker lifecycle is covered by the object protocol suite.
        db.execute("CREATE TEMP TABLE tasks(id text,current_attempt_id text,status text)")
        db.execute("""CREATE TEMP TABLE dataset_import_requests(task_id text,dataset_id text,error text,
                      preview jsonb,registration_warning text,retry_at timestamptz)""")
        db.execute("INSERT INTO tasks VALUES ('task',%s,'SUCCEEDED')", (attempt["attempt_id"],))
        db.execute("INSERT INTO dataset_import_requests(task_id) VALUES('task')")
        store = SimpleNamespace(db=db, get=lambda _:attempt, unit_of_work=db.transaction,
                                guard_attempt=lambda _:db.transaction())
        @contextmanager
        def verify(handle, current):
            assert current is attempt and handle.attempt_id == attempt["attempt_id"]
            assert entry_size(slot) == 3
            yield SimpleNamespace(result={"value":{}},assert_current=lambda:None)

        runner = SimpleNamespace(executor=SimpleNamespace(store=store), configuration=SimpleNamespace(), verify=verify)
        service = SimpleNamespace(publish_import=lambda result, checksum:{"id":"registered-dataset"})
        publisher = SimpleNamespace(store=store, runner=runner, service=service)
        row = {"task_id":"task", "current_attempt_id":attempt["attempt_id"], "archive_sha256":"c"*64}
        with pytest.raises(ReplicaCacheStateError, match="Invalid object cache reservation"):
            DatasetImports._publish(publisher, row)
        assert db.execute("SELECT dataset_id,error FROM dataset_import_requests").fetchone() == (None,None)
        (slot / "size").write_text("3")
        DatasetImports._publish(publisher, row)
        assert db.execute("SELECT dataset_id,error FROM dataset_import_requests").fetchone() == ("registered-dataset",None)
