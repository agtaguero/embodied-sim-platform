from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict, replace
import hashlib
import json
import secrets
from uuid import uuid4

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
        if inspection == "shared":
            volume = uuid4()
            with connect(postgres_credentials[0]) as db:
                db.execute("""INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds)
                    VALUES(%s,100,200,120)""", (volume,))
            paused = clients[0].post("/api/datasets/import", headers=headers, content=archive)
            assert paused.status_code == 503 and paused.json()["detail"] == "STORAGE_ADMISSION_PAUSED"
            with connect(postgres_credentials[0]) as db:
                for table in ("tasks", "artifact_uploads", "input_reservations", "dataset_import_requests"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
                db.execute("SELECT report_workstation_storage(%s,300)", (volume,))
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
