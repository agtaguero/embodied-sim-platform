"""Exercise the public inspection and dataset writers with their deployment role."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from tests.control_plane.test_postgres_split import api_db  # noqa: F401
from tests.data_assets.test_dataset_assets_bridge import published, services  # noqa: F401
from tests.resources.test_asset_inspection_api import api, create, route  # noqa: F401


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
