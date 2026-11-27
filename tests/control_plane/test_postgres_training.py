"""Real PostgreSQL admission and S3 freezing with the public API database role."""
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.app.public_dispatch import PublicDispatch
from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
from local_platform.cluster_execution.service import ClusterService
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from local_platform.training.api import TrainingService, mount_training_api
from local_platform.training.contracts import HANDLER
from tests.control_plane import test_postgres_artifacts as artifacts
from tests.control_plane import test_postgres_split as split

base_rig = split.base_rig
api_db = split.api_db
objects = artifacts.objects


@pytest.fixture
def training_api(postgres_credentials, api_db, base_rig, objects, tmp_path, monkeypatch):
    activate(postgres_credentials[0], empty=True)
    profile = replace(base_rig.profile, handlers=(HANDLER,))
    config = replace(base_rig.config, artifact_backend="s3", callback_url="https://controller.example/internal/v1", volumes=(), profiles={profile.id: profile}, routes={"training": profile.id})
    with ExitStack() as stack:
        store = stack.enter_context(closing(PostgresAttemptStore(tmp_path / "api", database=PostgresAttemptDatabase(api_db[0], None))))
        protocol = PublicDispatch(store, config)
        protocol.artifacts = ArtifactStore(store, objects[1])
        generation = SimpleNamespace(manager=SimpleNamespace(cluster_execution=ClusterService(protocol)))
        archive = tmp_path / "fixture.zip"
        archive.write_bytes(b"fixed training input; archive validation is tested independently")
        fixed = {"dataset_id": "dataset-test", "dataset_sha256": "c" * 64, "export_id": "export-" + "a" * 32,
                 "size_bytes": archive.stat().st_size, "sha256": sha256(archive.read_bytes()).hexdigest()}
        def source(self, dataset_id, export_id):
            if dataset_id != fixed["dataset_id"] or export_id != fixed["export_id"]:
                raise ValueError("wrong export")
            return archive, {"observation_keys": ["observation.joints"], "action_keys": ["action"],
                             "report": {"features": {"observation.joints": {"shape": [2]}}}}, fixed
        monkeypatch.setattr(TrainingService, "source", source)
        app = FastAPI()
        mount_training_api(app, generation)
        client = stack.enter_context(TestClient(app))
        yield client, store, profile, fixed


def test_training_replays_cancel_and_freezes_inputs_under_api_role(training_api, postgres_credentials):
    api, store, profile, fixed = training_api
    body = {"dataset_id": "dataset-test", "export_id": fixed["export_id"], "observation_keys": ["observation.joints"], "steps": 3}
    headers = {"Idempotency-Key": "training-test"}
    response = api.post("/api/trainings", json=body, headers=headers)
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["status"] == "QUEUED" and receipt["attempts"] == []
    assert receipt["resources"] == profile.resources.to_dict()
    assert receipt["input_identity"] == fixed
    assert api.post("/api/trainings", json=body, headers=headers).json()["task_id"] == receipt["task_id"]
    assert api.post("/api/trainings", json=body | {"steps": 4}, headers=headers).status_code == 409
    assert api.get("/api/trainings?dataset_id=dataset-other").json() == {"items": []}
    assert api.get("/api/trainings?dataset_id=dataset-test").json()["items"][0]["task_id"] == receipt["task_id"]
    assert api.get(receipt["status_url"] + "/files/checkpoint.pt").status_code == 409
    assert api.get(receipt["status_url"] + "/files/request.json").status_code == 404
    with store.unit_of_work(read_only=True):
        spec = json.loads(store.db.execute("SELECT spec FROM tasks WHERE id=%s", (receipt["task_id"],)).fetchone()[0])
    assert spec["handler"] == HANDLER
    assert spec["payload"]["invocation"]["request"]["input_identity"] == fixed
    assert spec["payload"]["artifact_ref"].startswith("artifact://default/")
    with connect(postgres_credentials[0]) as admin:
        admin.execute("UPDATE queue_limits SET accepting=false")
    assert api.post("/api/trainings", json=body, headers=headers).status_code == 202
    assert api.post("/api/trainings", json=body, headers={"Idempotency-Key": "closed"}).status_code == 503
    cancelled = api.post(receipt["status_url"] + "/cancel", headers={"Idempotency-Key": "cancel-training"},
                         json={"expected_revision": receipt["revision"]})
    assert cancelled.status_code == 202, cancelled.text
    assert api.get(receipt["status_url"]).json()["status"] == "CANCELLED"
    assert api.get('/api/trainings/' + str(uuid4())).status_code == 404


def test_training_download_cannot_read_another_scope(training_api):
    api, store, profile, fixed = training_api
    response = api.post('/api/trainings', headers={'Idempotency-Key': 'one'}, json={
        'dataset_id': 'dataset-test', 'export_id': fixed['export_id'], 'observation_keys': ['observation.joints']})
    assert response.status_code == 202, response.text
    identifier = response.json()['task_id']
    original = store.task_detail
    def unrelated(task_id, *, project):
        return dict(original(task_id, project=project), scope='generation')
    store.task_detail = unrelated
    assert api.get('/api/trainings/' + identifier).status_code == 404
    assert api.get('/api/trainings/' + identifier + '/files/checkpoint.pt').status_code == 404


def test_width_limit_is_enforced_before_ledger_admission(training_api, monkeypatch):
    api, store, _, fixed = training_api
    original = TrainingService.source
    keys = ["observation.a", "observation.b", "observation.c"]
    def wide(self, dataset_id, export_id):
        archive, source, identity = original(self, dataset_id, export_id)
        return archive, {**source, "observation_keys": keys,
                         "report": {"features": {key: {"shape": [256]} for key in keys}}}, identity
    monkeypatch.setattr(TrainingService, "source", wide)
    body = {"dataset_id": "dataset-test", "export_id": fixed["export_id"], "observation_keys": keys[:2]}
    accepted = api.post("/api/trainings", headers={"Idempotency-Key": "width-512"}, json=body)
    assert accepted.status_code == 202, accepted.text
    rejected = api.post("/api/trainings", headers={"Idempotency-Key": "width-768"},
                        json={**body, "observation_keys": keys})
    assert rejected.status_code == 422 and "512" in rejected.text
    assert len(api.get("/api/trainings?dataset_id=dataset-test").json()["items"]) == 1
    with store.unit_of_work(read_only=True):
        assert store.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
