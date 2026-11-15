"""Metadata registration must not promote source claims into checked datasets."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.models import CustomSource, DeriveVersion, RegisterAsset
from local_platform.data_assets.registry import OfficialSourceRegistry, digest


@pytest.fixture
def registry():
    return OfficialSourceRegistry()


@pytest.fixture
def service(tmp_path, registry):
    value = DataAssetService(tmp_path / "isolated", registry=registry)
    yield value
    value.close()


@pytest.fixture
def client(service):
    app = FastAPI()
    mount_data_assets_api(app, service)
    with TestClient(app) as client:
        yield client


def custom(name="User demonstrations", *, checksum=None, split=None, **changes):
    source = {"task_ids": ["test-task"], "robot_ids": ["test-robot"],
              "files": [{"path": "data.h5", "sha256": checksum}] if checksum else []}
    return dict(name=name, custom_source=dict(source, **changes), split=split)


def test_official_registry_reads_only_fixed_definitions(registry):
    inventory = registry.list()
    assert inventory["total"] == 148
    assert len({row["id"] for row in inventory["items"]}) == 148
    assert {row["benchmark_id"] for row in inventory["items"]} == {"libero", "maniskill", "robocasa"}
    assert all(row["availability"] == "REGISTERED" and row["integrity"] == "NOT_CHECKED" for row in inventory["items"])
    assert all(len(row["evidence"]["source_record_sha256"]) == 64 for row in inventory["items"])
    inventory["items"][0]["publisher"] = "forged"
    assert registry.list()["items"][0]["publisher"] != "forged"


def test_registration_does_not_touch_files_network_or_generation(service, registry, tmp_path, monkeypatch):
    import subprocess
    import urllib.request
    def forbidden(*args, **kwargs):
        pytest.fail("Metadata registration must not execute or acquire content")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    source = registry.list()["items"][0]
    result = service.register({"name": "Official original", "official_source_id": source["id"]})
    version = result["latest_version"]
    descriptor = version["descriptor"]
    assert descriptor["publication"]["kind"] == "OFFICIAL_RELEASE"
    assert descriptor["publication"]["evidence"] == source["evidence"]
    assert descriptor["files"] == source["files"]
    assert version["availability"] == "REGISTERED"
    assert {version[key] for key in ("integrity", "readability", "task_result")} == {"NOT_CHECKED"}
    assert list((tmp_path / "isolated").glob("*"))
    assert all(path.name.startswith("data-assets.sqlite3") for path in (tmp_path / "isolated").iterdir())


def test_http_registration_strict_source_authority_and_duplicate(client, registry):
    source_id = registry.list()["items"][0]["id"]
    response = client.post("/api/data-assets", json={"name": "Official", "official_source_id": source_id},
                           headers={"Idempotency-Key": "one"})
    assert response.status_code == 201
    assert client.post("/api/data-assets", json={"name": "Official", "official_source_id": source_id},
                       headers={"Idempotency-Key": "one"}).json() == response.json()
    assert client.post("/api/data-assets", json={"name": "Changed", "official_source_id": source_id},
                       headers={"Idempotency-Key": "one"}).status_code == 409
    assert client.post("/api/data-assets", json={"name": "Duplicate", "official_source_id": source_id}).status_code == 409
    for request in ({"name": "Forged", "official": True},
                    {"name": "Forged", "official_source_id": "unknown"},
                    {"name": "Forged", "official_source_id": source_id, "custom_source": {}},
                    {"name": "Forged", "official_source_id": source_id, "integrity": "PASSED"},
                    {"name": "Forged", "custom_source": {"publication_kind": "OFFICIAL_RELEASE"}}):
        assert client.post("/api/data-assets", json=request).status_code == 422


def test_custom_official_claim_never_becomes_verified_release(service):
    result = service.register(custom(claimed_official=True, publisher="User claim", benchmark_id="libero",
                                     declared_purposes=["PRETRAIN"]))
    version = result["latest_version"]
    assert version["descriptor"]["scope"]["kind"] == "CUSTOM"
    publication = version["descriptor"]["publication"]
    assert publication["kind"] == "CUSTOM_SOURCE" and publication["claimed_official"]
    assert publication["evidence"]["official_claim_verified"] is False
    assert version["descriptor"]["usage"]["declared_purposes"] == ["PRETRAIN"]
    assert version["descriptor"]["usage"]["platform_purposes"] == []


@pytest.mark.parametrize("source", [
    {"source_url": "file:///etc/passwd"}, {"source_url": "https://user:secret@example.com/data"},
    {"source_url": "https://example.com/data?token=secret"}, {"source_url": "https://example.com/#fragment"},
    {"files": [{"path": "../escape"}]}, {"files": [{"path": "/absolute"}]},
    {"files": [{"path": "a//b"}]}, {"files": [{"path": "a", "size_bytes": True}]},
    {"files": [{"path": "a", "sha256": "wrong"}]}, {"task_ids": ["", "task"]},
    {"task_ids": ["task", "task"]}, {"files": [{"path": "a"}, {"path": "a"}]},
])
def test_custom_metadata_is_bounded_and_never_an_arbitrary_location(source):
    with pytest.raises(ValueError):
        CustomSource.model_validate(source)


def test_versions_are_immutable_derived_and_retain_parent_identity(service, registry):
    source = registry.list()["items"][0]
    asset = service.register({"name": "Original", "official_source_id": source["id"], "split": "TRAIN"})
    original = asset["latest_version"]
    spec = {"parent_version_ids": [original["id"]], "process_kind": "CONVERSION", "method_id": "format-v1",
            "parameters": {"format": "hdf5"}, "purposes": ["FINETUNE"]}
    derived = service.derive(asset["id"], spec, "convert")
    assert service.derive(asset["id"], spec, "convert") == derived
    assert derived["version"] == 2
    assert derived["descriptor"]["publication"]["kind"] == "PLATFORM_DERIVED"
    assert derived["descriptor"]["scope"]["kind"] == "CUSTOM"
    assert derived["descriptor"]["process"]["parent_version_ids"] == [original["id"]]
    assert derived["descriptor"]["lineage"] == original["descriptor"]["lineage"]
    assert derived["descriptor"]["usage"]["platform_split"] == "TRAIN"
    assert derived["descriptor"]["files"] == []
    assert derived["integrity"] == derived["task_result"] == "NOT_CHECKED"
    assert service.version(original["id"]) == original
    assert digest(derived["descriptor"]) == derived["descriptor_sha256"]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with service.repository.transaction() as db:
            db.execute("UPDATE versions SET descriptor='{}' WHERE id=?", (original["id"],))
    with pytest.raises(sqlite3.IntegrityError, match="archive"):
        with service.repository.transaction() as db:
            db.execute("DELETE FROM versions WHERE id=?", (original["id"],))


def test_parent_lineage_blocks_cross_split_and_duplicate_hash_claims(service):
    train = service.register(custom(checksum="a" * 64, split="TRAIN"))
    parent = train["latest_version"]["id"]
    with pytest.raises(HTTPException) as error:
        service.derive(train["id"], {"parent_version_ids": [parent], "process_kind": "AUGMENTATION", "split": "TEST"})
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        service.register(custom(name="Renamed", checksum="a" * 64, split="DEV"))
    assert error.value.status_code == 409
    other = service.register(custom(name="Test", checksum="b" * 64, split="TEST"))
    with pytest.raises(HTTPException) as error:
        service.derive(train["id"], {"parent_version_ids": [parent, other["latest_version"]["id"]], "process_kind": "COMPOSITION"})
    assert error.value.status_code == 409
    assert service.asset(train["id"])["version_count"] == 1
    assert service.list_assets()["total"] == 2


def test_corrupted_descriptor_cannot_be_read_or_used_as_parent(client, service):
    asset = service.register(custom())
    version_id = asset["latest_version"]["id"]
    target = service.register(custom(name="Separate derivation target"))
    corrupted = asset["latest_version"]["descriptor"]
    corrupted["usage"]["platform_split"] = "TEST"
    # Simulate out-of-band database corruption, beyond the normal immutable API.
    with service.repository.transaction() as db:
        db.execute("DROP TRIGGER immutable_version")
        db.execute("UPDATE versions SET descriptor=? WHERE id=?", (json.dumps(corrupted), version_id))
    assert client.get(f"/api/data-asset-versions/{version_id}").status_code == 409
    assert client.get(f"/api/data-assets/{asset['id']}").status_code == 409
    assert client.post(f"/api/data-assets/{target['id']}/versions", json={
        "parent_version_ids": [version_id], "process_kind": "CONVERSION"}).status_code == 409
    assert service.asset(target["id"])["version_count"] == 1


def test_registration_preserves_declared_and_platform_usage(service):
    result = service.register(custom(declared_split="DEV", declared_purposes=["VALIDATION"]))
    usage = result["latest_version"]["descriptor"]["usage"]
    assert usage == {"declared_split": "DEV", "platform_split": "DEV", "declared_purposes": ["VALIDATION"], "platform_purposes": []}
    with pytest.raises(HTTPException) as error:
        service.register(custom(split="TRAIN", declared_split="TEST"))
    assert error.value.status_code == 409


def test_archive_preserves_families_and_reference_lifecycle(client):
    asset = client.post("/api/data-assets", json=custom(checksum="a" * 64, split="TRAIN")).json()
    parent = asset["latest_version"]["id"]
    derived = client.post(f"/api/data-assets/{asset['id']}/versions", json={
        "parent_version_ids": [parent], "process_kind": "REPLAY"}).json()
    base = f"/api/data-asset-versions/{parent}"
    assert client.put(base + "/archived", json={"archived": True}).status_code == 409
    assert client.get(base + "/references").json()["items"] == [{"kind": "DERIVED_VERSION", "id": derived["id"]}]
    assert client.put(f"/api/data-asset-versions/{derived['id']}/archived", json={"archived": True}).status_code == 200
    reference = {"owner_kind": "EXPORT", "owner_id": "export-1"}
    assert client.post(base + "/references", json=reference).status_code == 201
    assert client.put(base + "/archived", json={"archived": True}).status_code == 409
    assert client.request("DELETE", base + "/references", json=reference).status_code == 200
    assert client.put(base + "/archived", json={"archived": True}).json()["archived"]
    assert client.post(base + "/references", json=reference).status_code == 409
    assert client.put(f"/api/data-asset-versions/{derived['id']}/archived", json={"archived": False}).status_code == 409
    assert client.post("/api/data-assets", json=custom(checksum="a" * 64, split="TEST")).status_code == 409
    assert client.put(base + "/archived", json={"archived": False}).status_code == 200
    assert client.put(f"/api/data-asset-versions/{derived['id']}/archived", json={"archived": False}).status_code == 200


def test_pagination_literal_search_filter_and_http_contract(client, registry):
    for index in range(3):
        assert client.post("/api/data-assets", json=custom(name=f"Custom_{index}%")).status_code == 201
    source = registry.list()["items"][0]
    official = client.post("/api/data-assets", json={"name": "Official", "official_source_id": source["id"]}).json()
    pages = [client.get("/api/data-assets", params={"page": page, "page_size": 2}).json() for page in (1, 2)]
    assert all(page["total"] == 4 and page["pages"] == 2 for page in pages)
    assert len({item["id"] for page in pages for item in page["items"]}) == 4
    assert client.get("/api/data-assets", params={"query": "%"}).json()["total"] == 3
    assert client.get("/api/data-assets", params={"query": "' OR 1=1 --"}).json()["total"] == 0
    filtered = client.get("/api/data-assets", params={"benchmark_id": source["benchmark_id"], "publication_kind": "OFFICIAL_RELEASE"}).json()
    assert filtered["total"] == 1 and filtered["items"][0]["id"] == official["id"]
    assert client.get("/api/data-assets", params={"page_size": 101}).status_code == 422
    assert client.get("/api/data-assets", params={"publication_kind": "forged"}).status_code == 422
    assert client.get("/api/data-assets/missing").status_code == 404
    assert client.get("/api/data-asset-versions/missing").status_code == 404
    assert client.get(f"/api/data-assets/{official['id']}/versions").json()["items"] == official["versions"]
    assert client.get("/api/data-asset-sources").json()["total"] == 148


def test_concurrent_connections_idempotency_and_restart(tmp_path, registry):
    first = DataAssetService(tmp_path / "shared", registry=registry)
    second = DataAssetService(tmp_path / "shared", registry=registry)
    spec = custom(checksum="d" * 64, split="TRAIN")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(service.register, spec, "same") for service in (first, second)]
            results = [future.result() for future in futures]
        assert results[0] == results[1]
        assert first.list_assets()["total"] == 1
        version = results[0]["latest_version"]
    finally:
        first.close()
        second.close()
    reopened = DataAssetService(tmp_path / "shared", registry=registry)
    try:
        assert reopened.version(version["id"]) == version
        assert reopened.register(spec, "same") == results[0]
        with pytest.raises(HTTPException):
            reopened.register(custom(checksum="d" * 64, split="DEV"))
    finally:
        reopened.close()


def test_parameter_budget_and_duplicate_parents_are_rejected():
    for parameters in ({"invalid": float("nan")}, {"large": "x" * 65536}):
        with pytest.raises(ValueError):
            DeriveVersion.model_validate({"parent_version_ids": ["parent"], "process_kind": "CONVERSION", "parameters": parameters})
    with pytest.raises(ValueError):
        DeriveVersion.model_validate({"parent_version_ids": ["parent", "parent"], "process_kind": "CONVERSION"})
    with pytest.raises(ValueError):
        RegisterAsset.model_validate({"name": "Missing source"})
