"""Exercise the public inspection and dataset writers with their deployment role."""

import hashlib
import json
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.control_plane.test_postgres_split import api_db, base_rig  # noqa: F401
from tests.data_assets.test_dataset_assets_bridge import published, services  # noqa: F401
from tests.resources.test_asset_inspection_api import api, create, route  # noqa: F401
from tests.resources import test_resource_execution as native_resources

system = native_resources.system


@pytest.fixture(autouse=True)
def api_domain_role(postgres_credentials, api_db, monkeypatch):  # noqa: F811
    from local_platform.migration.importer import activate

    activate(postgres_credentials[0], empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
    return api_db[1]


def test_api_role_inspects_mjcf_and_reads_geometry(api, api_domain_role):  # noqa: F811
    client, resources, _, _ = api
    assert resources.repository.db.execute("SELECT current_user").fetchone()[0] == api_domain_role
    record = create(client)
    response = client.post(route(record), json={"steps": 10})
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["status"] == "completed", report.get("error")
    assert report["physics"]["completed_steps"] == 10
    geometry = client.get(report["geometry"]["url"])
    assert geometry.status_code == 200
    assert hashlib.sha256(geometry.content).hexdigest() == report["geometry"]["sha256"]
    assert client.get(route(record)).json()["items"][0] == report


def test_api_role_reads_the_deleted_fixed_version_from_its_journal(api, api_domain_role):  # noqa: F811
    from local_platform.resources.service import content

    client, resources, _, _ = api
    assert resources.repository.db.execute("SELECT current_user").fetchone()[0] == api_domain_role
    original = create(client)
    revision = content(original)
    revision["name"] = "Edited resource"
    edited = resources.new_version(original["resource_id"], original["version_id"], revision)
    resources.delete(original["resource_id"], original["version_id"])
    retired = resources.repository.deleted_content(original["resource_id"], original["content_sha256"])
    assert retired["version_id"] == original["version_id"] and content(retired) == content(original)
    assert resources.repository.deleted_content(original["resource_id"], edited["content_sha256"]) is None


@pytest.mark.native
def test_api_role_records_native_sample_and_trial(system, api_domain_role):
    pytest.importorskip("mujoco")
    from psycopg.errors import InsufficientPrivilege
    from local_platform.resources.service import reference

    resources, _, client = system
    assert resources.repository.db.execute("SELECT current_user").fetchone()[0] == api_domain_role
    template = client.post("/api/resource-execution/templates/panda-push", json={"name": "Role trial"})
    assert template.status_code == 201, template.text
    sampled = client.post("/api/resource-execution/instances", json={"task": reference(template.json()["task"]), "seed": 7})
    assert sampled.status_code == 201, sampled.text
    ref = reference(sampled.json()["instance"])
    for statement in ("UPDATE native_resource_instances SET snapshot_sha256=snapshot_sha256 WHERE version_id=?",
                      "DELETE FROM native_resource_instances WHERE version_id=?"):
        with pytest.raises(InsufficientPrivilege), resources.repository.transaction():
            resources.repository.db.execute(statement, (ref["version_id"],))
    trial = client.post("/api/resource-execution/trials", json={"instance": ref, "max_steps": 8})
    assert trial.status_code == 201, trial.text
    document = trial.json()
    assert document["status"] == "completed", document["error"]
    path = "/api/resource-execution/trials/" + document["trial_id"]
    assert client.get(path).json()["snapshot_sha256"] == sampled.json()["native_validation"]["snapshot_sha256"]
    assert client.delete(path).status_code == 200
    assert client.get(path).status_code == 404


def test_api_role_retains_composed_snapshot_without_rewrite(tmp_path, api_domain_role):
    from psycopg.errors import InsufficientPrivilege
    from tests.resources.test_composed_tasks_api import application, make_task, sample

    # The physics response uses the composed-task fixture; the deployment role,
    # resource transaction and snapshot ledger are real PostgreSQL operations.
    with application(tmp_path / "composed-api") as (client, resources, _, _):
        assert resources.repository.db.execute("SELECT current_user").fetchone()[0] == api_domain_role
        response = sample(client, make_task(client))
        assert response["native_validation"]["status"] == "sampled"
        version = response["instance"]["version_id"]
        assert resources.repository.db.execute("SELECT content_sha256 FROM composed_task_instances WHERE version_id=?",
                                              (version,)).fetchone()[0] == response["instance"]["content_sha256"]
        with pytest.raises(InsufficientPrivilege), resources.repository.transaction():
            resources.repository.db.execute("DELETE FROM composed_task_instances WHERE version_id=?", (version,))


def test_split_inspection_replicas_only_recover_their_own_staging(api, tmp_path):  # noqa: F811
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.resources.service import reference
    from tests.resources.test_asset_inspection_api import XML

    client, resources, files, _ = api
    def writable():
        assert resources.repository.db.execute("SELECT state FROM sim_platform.domain_authority").fetchone()[0] == "ACTIVE"
    capacity = SimpleNamespace(public_admission=True, cluster_execution=object(), check_writable=writable)
    a = AssetInspectionService(files, tmp_path / "first-replica", capacity=capacity)
    b = AssetInspectionService(files, tmp_path / "second-replica", capacity=capacity)
    record = create(client)
    with a._gate():
        pending = {"id": "ain-replica-owned", "status": "running", "created_at": "previous",
                   "resource": reference(record), "staging_directory_id": a.owner_gate.directory_id}
        with resources.repository.transaction():
            resources.repository.db.execute("INSERT INTO asset_inspections VALUES(?,?,?,?)",
                (pending["id"], record["version_id"], pending["created_at"], json.dumps(pending)))
            resources.repository.pin("asset_inspection", pending["id"], record["version_id"])
        scratch = a._create_staging(pending)
        (scratch / "files").mkdir()
        (scratch / "files/model.xml").write_bytes(XML)
        with b._gate():
            assert a._gate_fd is not None and b._gate_fd is not None
            assert a.owner_gate.directory_id != b.owner_gate.directory_id
            assert b.history(record["resource_id"], record["version_id"])["items"][0]["status"] == "running"
            assert (scratch / "files/model.xml").read_bytes() == XML
    restarted = AssetInspectionService(files, tmp_path / "first-replica", capacity=capacity)
    with restarted._gate():
        recovered = restarted.history(record["resource_id"], record["version_id"])["items"][0]
        assert recovered["staging_cleanup"]["status"] == "completed" and recovered["status"] == "interrupted"
        assert not scratch.exists()


def test_async_mjcf_receipt_replays_across_replicas_and_expires_before_work(
        api, api_db, base_rig, postgres_credentials, tmp_path):  # noqa: F811
    from local_platform.app.public_dispatch import PublicCapacity
    from local_platform.asset_inspection.api import mount_asset_inspection_api
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.persistence.postgres import connect
    from local_platform.resource_files.service import ResourceFileService
    from local_platform.resources.service import ResourceService

    client, _, _, _ = api
    resource = create(client)
    url = route(resource)
    headers = {'Prefer': 'respond-async', 'Idempotency-Key': 'mjcf-one'}
    profile = replace(base_rig.profile, handlers=('cli.resource_inspection',))
    config = replace(base_rig.config, profiles={profile.id: profile})

    @contextmanager
    def api_replica(name):
        with ExitStack() as replica:
            root = tmp_path / name
            ledger = replica.enter_context(closing(PostgresAttemptStore(
                root / 'ledger', database=PostgresAttemptDatabase(api_db[0], None))))
            capacity = PublicCapacity(SimpleNamespace(executor=AttemptProtocol(ledger, config)))
            resources = replica.enter_context(closing(ResourceService(root)))
            files = ResourceFileService(resources, root)
            app = FastAPI()
            mount_asset_inspection_api(app, AssetInspectionService(files, root, capacity=capacity))
            yield replica.enter_context(TestClient(app))

    with api_replica('api-one') as one, api_replica('api-two') as two:
        receipt = one.post(url, json={'steps': 10}, headers=headers)
        assert receipt.status_code == 202, receipt.text
        location, work = receipt.headers['location'], receipt.json()
        assert work['status'] == 'queued' and work['dispatch']['task_ids'] == []
        repeated = two.post(url, json={'steps': 10}, headers=headers)
        assert repeated.status_code == 202 and repeated.json()['id'] == work['id']
        assert repeated.json()['dispatch'] == work['dispatch']
        assert two.get(url).json()['items'][0]['id'] == work['id']
        assert two.post(url, json={'steps': 8}, headers=headers).status_code == 409
        assert one.get(location.replace(resource['resource_id'], 'different')).status_code == 404
        with connect(postgres_credentials[0]) as db:
            assert not db.execute("SELECT has_column_privilege(%s,'asset_inspection_requests','phase','UPDATE')",(api_db[1],)).fetchone()[0]
            assert db.execute("SELECT count(*) FROM sim_resources.resource_external_references WHERE owner_id=%s",(work['id'],)).fetchone() == (1,)
            db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp()-interval '1s' WHERE id=%s",(work['dispatch']['work_id'],))
            assert db.execute("SELECT expire_business_source(%s)",(work['dispatch']['work_id'],)).fetchone() == (True,)
            assert db.execute("SELECT count(*) FROM sim_resources.resource_external_references WHERE owner_id=%s",(work['id'],)).fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM tasks WHERE parent_work_id=%s",(work['dispatch']['work_id'],)).fetchone() == (0,)
        status = two.get(location)
        assert status.status_code == 200 and status.json()['status'] == 'expired'
        assert two.post(url, json={'steps': 10}, headers=headers).status_code == 200


def test_api_role_links_import_and_preserves_check_history(services, api_domain_role):  # noqa: F811
    from psycopg.errors import InsufficientPrivilege

    generation, assets, bridge = services
    assert assets.repository.db.execute("SELECT current_user").fetchone()[0] == api_domain_role
    manifest = published(generation, imported=True)
    association = bridge.ensure_published(manifest)
    assert bridge.ensure_published(manifest) == association
    version = assets.version(association["version_id"])
    assert version["descriptor"]["process"]["source_refs"]["manifest_sha256"] == manifest["sha256"]
    assert version["descriptor"]["lineage"]["family_ids"] == [manifest["episodes"][0]["source_family_id"]]
    for entry in version["descriptor"]["files"]:
        content = bridge.read_file(association["version_id"], entry["path"])
        assert (len(content), hashlib.sha256(content).hexdigest()) == (entry["size_bytes"], entry["sha256"])
    assert bridge.check(association["version_id"])["integrity"] == "PASSED"
    with pytest.raises(InsufficientPrivilege), assets.repository.transaction() as db:
        db.execute("DELETE FROM managed_checks WHERE version_id=?", (association["version_id"],))
