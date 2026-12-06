"""Exercise the public inspection and dataset writers with their deployment role."""

import hashlib
import json
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.control_plane import test_postgres_split as split
from tests.data_assets.test_dataset_assets_bridge import published, services  # noqa: F401
from tests.resources.test_asset_inspection_api import api, create, route  # noqa: F401
from tests.resources import test_resource_execution as native_resources
from tests.resources import test_scene_composition_api as scene_cases
from tests.resources.test_scene_composition_api import scene

api_db, base_rig = split.api_db, split.base_rig
scene_api = scene_cases.api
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


def test_replacement_inspection_waits_for_writer_and_last_worker(api, base_rig, postgres_credentials, tmp_path):  # noqa: F811
    from local_platform.asset_inspection.ownership import report_writer
    from local_platform.asset_inspection.service import AssetInspectionService, encoded
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.resource_files.service import ResourceFileService
    from local_platform.resources.service import ResourceService

    client, _, _, _ = api
    resource = create(client)
    capacity = SimpleNamespace(cluster_execution=object(), public_admission=True, check_writable=lambda: None)
    with ExitStack() as stack:
        def replica(name):
            root = tmp_path / name
            resources = stack.enter_context(closing(ResourceService(root)))
            return AssetInspectionService(ResourceFileService(resources, root), root, capacity=capacity)

        writer, peer = replica('pod-a'), replica('pod-b')
        store = stack.enter_context(closing(PostgresAttemptStore(tmp_path / 'ledger',
                        database=PostgresAttemptDatabase(*postgres_credentials))))
        spec = AttemptProtocol(store, base_rig.config).frozen_request(
            handler='cpu.probe', payload={}, profile_id=base_rig.profile.id)
        ref = (resource['resource_id'], resource['version_id'])
        _, report = writer.initial_report(*ref, 10)
        source = 'inspection-unit'
        lease = SimpleNamespace(remote=True, scope='asset_inspection', run_id=source)

        def observed():
            peer.recover_idle()
            current = peer.history(*ref)['items'][0]
            pins = peer.repo.external_incoming([ref[1]])
            return current['status'], any(pin['owner_id'] == report['id'] for pin in pins)

        with writer._gate(), report_writer(writer.repo, report, writer.owner_gate.directory_id, lease):
            with writer.repo.transaction():
                writer.repo.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',
                    (report['id'], ref[1], report['created_at'], encoded(report).decode()))
                writer.repo.pin('asset_inspection', report['id'], ref[1])
            scratch = writer._create_staging(report)
            assert observed() == ('running', True)
            task = store.accept_task(lease.scope, source + '-round-2-worker-1', 'round-two', spec)
            writer.repo.db.close()
        assert observed() == ('running', True)
        attempt = store.prepare_queued(base_rig.config.namespace)
        assert attempt['task_id'] == task['id']
        # A terminal status alone does not establish that the allocated Pod has stopped.
        with store.unit_of_work():
            store.db.execute("UPDATE tasks SET status='FAILED' WHERE id=%s", (task['id'],))
        assert observed() == ('running', True)
        with store.unit_of_work():
            store.db.execute('UPDATE task_attempts SET reclaimed=true WHERE attempt_id=%s', (attempt['attempt_id'],))
        assert observed() == ('interrupted', False)
        assert observed() == ('interrupted', False)
        assert scratch.is_dir()
        status = peer.history(*ref)['items'][0]['staging_cleanup']
        assert status == {'status': 'detached', 'directory_id': writer.owner_gate.directory_id}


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


def test_ten_full_inspections_keep_older_request_keys_and_stage_results(
        api, api_db, base_rig, postgres_credentials, tmp_path, monkeypatch):  # noqa: F811
    from psycopg import sql
    from local_platform.asset_inspection.jobs import InspectionJobs
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.persistence.access import grant_controller_role
    from local_platform.persistence.postgres import connect
    from local_platform.resource_files.service import ResourceFileService
    from local_platform.resources.service import ResourceService
    from tests.resources.test_asset_inspection_api import fake_result

    client, _, _, front = api
    record = create(client)
    url = route(record)
    monkeypatch.setattr(front, 'jobs', InspectionJobs(front))
    monkeypatch.setattr(front.jobs, 'profile', lambda: base_rig.profile)
    with closing(connect(postgres_credentials[0])) as bootstrap:
        role = api_db[1] + '_inspection'
        bootstrap.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(role)))
        try:
            grant_controller_role(postgres_credentials[0], role)
            monkeypatch.setenv('SIM_PLATFORM_DATABASE_CREDENTIAL_FILE', str(postgres_credentials[0]))
            with closing(ResourceService(tmp_path)) as resources:
                db = resources.repository.db
                db.connection.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
                assert db.execute('SELECT current_user').fetchone()[0] == role
                service = AssetInspectionService(ResourceFileService(resources, tmp_path), tmp_path / 'controller',
                            capacity=front.capacity, runner=lambda *args: fake_result())
                service.jobs = InspectionJobs(service)
                monkeypatch.setattr(service.jobs, 'profile', lambda: base_rig.profile)
                ids, reports, headers = [], [], []
                for i in range(11):
                    header = {'Prefer': 'respond-async', 'Idempotency-Key': f'report-{i}'}
                    receipt = client.post(url, json={'steps': 10}, headers=header)
                    assert receipt.status_code == 202
                    ids.append(receipt.json()['id'])
                    headers.append(header)
                    service.jobs.execute(ids[-1])
                    report = client.get(receipt.headers['Location']).json()
                    assert report['status'] == 'completed' and report['physics']['completed_steps'] == 10
                    reports.append(report)
                    if i == 0:
                        # Simulate the full document stored by previous releases.
                        with resources.repository.transaction():
                            db.execute('UPDATE sim_platform.asset_inspection_requests SET document=?::jsonb WHERE id=?',
                                       (json.dumps(report), ids[0]))
                assert len(set(ids)) == 11 and len(client.get(url).json()['items']) == 10
                assert db.execute('SELECT count(*) FROM asset_inspections').fetchone()[0] == 10
                assert db.execute('SELECT count(*) FROM asset_inspection_geometry').fetchone()[0] == 10
                assert client.get(reports[0]['geometry']['url']).status_code == 404
                latest = client.get(reports[-1]['geometry']['url'])
                assert latest.status_code == 200 and hashlib.sha256(latest.content).hexdigest() == reports[-1]['geometry']['sha256']
                replay = client.post(url, json={'steps': 10}, headers=headers[0])
                assert replay.status_code == 200 and replay.json()['id'] == ids[0]
                compact = replay.json()
                assert compact['archived'] and compact['physics']['completed_steps'] == 10
                assert compact['geometry']['sha256'] == reports[0]['geometry']['sha256']
                assert 'url' not in compact['geometry'] and 'model' not in compact
                assert client.post(url, json={'steps': 9}, headers=headers[0]).status_code == 409
                assert db.execute('SELECT count(*) FROM sim_platform.asset_inspection_requests').fetchone()[0] == 11
        finally:
            bootstrap.execute(sql.SQL('DROP OWNED BY {}').format(sql.Identifier(role)))
            bootstrap.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))


def test_scene_admission_binds_seed_and_version_without_colliding_with_asset_keys(
        scene_api, base_rig, monkeypatch):
    from local_platform.asset_inspection.jobs import InspectionJobs

    client, _, _, assets, scenes = scene_api
    for service in (assets, scenes):
        jobs = InspectionJobs(service)
        monkeypatch.setattr(service, "jobs", jobs)
        monkeypatch.setattr(jobs, "profile", lambda: base_rig.profile)
    asset = create(client)
    record = scene(client, [asset])
    url = f"/api/scene-compositions/{record['resource_id']}/versions/{record['version_id']}"
    headers = {"Prefer": "respond-async", "Idempotency-Key": "shared-key"}
    seed = 2**63 - 1
    request = {"steps": 10, "seed": seed}
    initial = client.post(url, json=request, headers=headers)
    assert initial.status_code == 202
    receipt = initial.json()
    assert receipt["settings"] == {"seed": seed, "seed_text": str(seed)}
    assert client.get(initial.headers["Location"]).json() == receipt
    assert client.post(url, json=request, headers=headers).json()["id"] == receipt["id"]
    assert client.post(url, json={**request, "seed": seed - 1}, headers=headers).status_code == 409
    other = client.post(route(asset), json={"steps": 10}, headers=headers)
    assert other.status_code == 202 and other.json()["id"] != receipt["id"]
    assert client.get(url + "/requests/" + other.json()["id"]).status_code == 404
    asset_location = other.headers["Location"]
    assert client.post(asset_location.replace(route(asset), url) + "/cancel").status_code == 404
    assert client.get(asset_location).json()["status"] == "queued"
    for location in (initial.headers["Location"], asset_location):
        for _ in range(2):
            cancelled = client.post(location + "/cancel")
            assert cancelled.status_code == 200, cancelled.text
            assert cancelled.json()["status"] == "cancelled"
        assert client.get(location).json()["status"] == "cancelled"
    for service, identifier in ((assets, other.json()["id"]), (scenes, receipt["id"])):
        assert service.jobs.repo.db.execute(
            "SELECT count(*) FROM resource_external_references WHERE owner_kind=? AND owner_id=?",
            ("inspection_request", identifier)).fetchone()[0] == 0
