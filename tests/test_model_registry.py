"""Registry lifecycle tests use fabricated checks, never native/quality evidence."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.integration.external_bindings import descriptor_digest
from local_platform.model_registry import Registry, mount_model_registry_api

RUNTIME = "9" * 64


def descriptor(**overrides):
    return {"schema_version": "external-policy-model.v1", "algorithm": "pi05-libero", "release_id": "r1",
            "weights_sha256": "a" * 64, "input_profile": "robot-observation-v1",
            "output_profile": "robot-action-v1", "prediction_horizon": 8, "execution_horizon": 4,
            "targets": ["libero-panda-osc-v1"], "weights_attestation": "provider_declared", **overrides}


@pytest.fixture
def registry(tmp_path):
    instance = Registry(tmp_path / "registry")
    yield instance
    instance.close()


def registered(registry, *, name="Release", declaration=None):
    family = registry.create_family("User policy")
    return registry.create_version(family["id"], name=name, descriptor=declaration or descriptor(), expected_revision=1)


def deployment(registry, version, *, port=8100, expected_revision=0):
    return registry.create_deployment(version["id"], endpoint_url=f"http://127.0.0.1:{port}",
                                      expected_revision=expected_revision, auth_env_var="MODEL_SERVICE_TOKEN")


def passed(registry, version, deploy, runtime=RUNTIME):
    return registry.record_validation(version["id"], deploy["id"], consumer_runtime_identity=runtime,
                                      passed=True, checks={"synthetic_protocol_fixture": True})


def test_display_names_do_not_enter_canonical_content_identity(registry):
    declaration = descriptor(provenance={"source": "用户模型 / résumé", "license": "研究许可"})
    version = registered(registry, declaration=declaration)
    another = registered(registry, name="Other display name", declaration=declaration)
    expected = hashlib.sha256(json.dumps(declaration, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert version["content_sha256"] == another["content_sha256"] == descriptor_digest(declaration) == expected
    assert version["manifest_sha256"] == expected and version["id"].startswith("mv_")
    family = registry.update_family(version["family_id"], expected_revision=2, name="Renamed family")
    saved = registry.get_version(version["id"])
    assert family["revision"] == 3 and saved["family_name"] == "Renamed family"
    assert saved["name"] == "Release" and saved["content_sha256"] == expected
    assert saved["status"] == "UNVERIFIED" and registry.model(saved["id"])["deployment"] is None
    changed = registered(registry, declaration=descriptor(release_id="r2"))
    assert changed["content_sha256"] != version["content_sha256"]


def test_revision_preconditions_serialize_concurrent_version_creation(registry):
    family = registry.create_family("Concurrent")
    other = Registry(registry.directory)
    def create(service):
        try:
            return service.create_version(family["id"], name="Concurrent version", descriptor=descriptor(), expected_revision=1)
        except HTTPException as exc:
            return exc.status_code
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, [registry, other]))
        assert sum(isinstance(value, dict) for value in results) == 1 and 409 in results
        assert registry.get_family(family["id"])["revision"] == 2
        assert registry.list_versions(family_id=family["id"])["total"] == 1
    finally:
        other.close()


def test_deployment_revision_changes_never_overwrite_or_reuse_validation(registry):
    version = registered(registry)
    first = deployment(registry, version)
    report = passed(registry, version, first)
    assert registry.model(version["id"])["status"] == "UNVERIFIED"
    assert registry.model(version["id"], consumer_runtime_identity=RUNTIME)["status"] == "READY"
    assert report["report_kind"] == "protocol_io" and not report["task_success_evaluated"]
    assert not report["quality_evaluated"] and report["weights_attestation"] == "provider_declared"
    with pytest.raises(HTTPException) as error:
        deployment(registry, version, port=8101)
    assert error.value.status_code == 409
    second = deployment(registry, version, port=8101, expected_revision=1)
    assert registry.get_deployment(first["id"])["endpoint_url"] == "http://127.0.0.1:8100"
    assert second["content_sha256"] != first["content_sha256"]
    current = registry.model(version["id"], consumer_runtime_identity=RUNTIME)
    assert current["status"] == "UNVERIFIED" and current["deployment_id"] == second["id"]
    frozen = registry.model(version["id"], deployment_id=first["id"], consumer_runtime_identity=RUNTIME)
    assert frozen["status"] == "READY" and frozen["validation"]["id"] == report["id"]


def test_latest_failure_and_runtime_change_invalidate_readiness(registry):
    version = registered(registry)
    deploy = deployment(registry, version)
    good = passed(registry, version, deploy)
    assert registry.model(version["id"], consumer_runtime_identity="8" * 64)["status"] == "UNVERIFIED"
    failed = registry.record_validation(version["id"], deploy["id"], consumer_runtime_identity="8" * 64,
                                        passed=False, checks={"protocol_fixture": False}, error="Synthetic failure")
    assert registry.latest_validation(version["id"])["id"] == failed["id"]
    assert registry.latest_validation(version["id"], deploy["id"], RUNTIME)["id"] == good["id"]
    assert registry.model(version["id"], consumer_runtime_identity=RUNTIME)["status"] == "UNVERIFIED"
    assert registry.list_validations(version["id"], page_size=1)["total"] == 2
    assert registry.get_validation(good["id"]) == good


@pytest.mark.parametrize("table", ["versions", "deployments", "validations"])
def test_database_protects_immutable_history(registry, table):
    version = registered(registry)
    deploy = deployment(registry, version)
    passed(registry, version, deploy)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with registry.transaction() as db:
            db.execute(f"UPDATE {table} SET id='changed'")
    with pytest.raises(sqlite3.IntegrityError, match="retained"):
        with registry.transaction() as db:
            db.execute(f"DELETE FROM {table}")
    assert registry.get_version(version["id"])["id"] == version["id"]


def test_archive_preserves_references_but_excludes_active_models(registry):
    version = registered(registry)
    deploy = deployment(registry, version)
    report = passed(registry, version, deploy)
    family = registry.update_family(version["family_id"], expected_revision=2, archived=True)
    assert family["archived"] and not registry.models(consumer_runtime_identity=RUNTIME)
    assert registry.model(version["id"], consumer_runtime_identity=RUNTIME)["status"] == "UNVERIFIED"
    assert registry.get_validation(report["id"]) == report
    for operation in [lambda: deployment(registry, version, expected_revision=1),
                      lambda: registry.create_version(family["id"], name="No", descriptor=descriptor(), expected_revision=3)]:
        with pytest.raises(HTTPException) as error:
            operation()
        assert error.value.status_code == 409
    registry.update_family(family["id"], expected_revision=3, archived=False)
    assert registry.model(version["id"], consumer_runtime_identity=RUNTIME)["status"] == "READY"


def test_history_filter_pagination_is_global_and_literal(registry):
    family = registry.create_family("100% user_policy")
    other = registered(registry, name="Unrelated", declaration=descriptor(algorithm="groot17-libero10"))
    for index in range(5):
        registry.create_version(family["id"], name=f"release_{index}", descriptor=descriptor(release_id=str(index)),
                                expected_revision=index + 1)
    page = registry.list_versions(algorithm="pi05-libero", q="release_", page=2, page_size=2)
    assert page["total"] == 5 and page["pages"] == 3
    assert [item["version"] for item in page["items"]] == [3, 2]
    assert registry.list_families(q="% user_")["total"] == 1
    assert registry.list_versions(q="%")["total"] == 0
    assert len(registry.models()) == 6
    assert registry.list_versions(family_id=other["family_id"])["total"] == 1


def test_registry_migration_retains_logical_ids_and_schema(tmp_path):
    source = Registry(tmp_path / "before")
    version = registered(source)
    deploy = deployment(source, version)
    report = passed(source, version, deploy)
    registry_id = source.registry_id
    source.close()
    shutil.copytree(tmp_path / "before", tmp_path / "container-volume")
    moved = Registry(tmp_path / "container-volume")
    try:
        assert moved.registry_id == registry_id
        assert moved.model(version["id"], consumer_runtime_identity=RUNTIME)["validation"] == report
        assert moved.get_deployment(deploy["id"]) == deploy
        assert str(tmp_path) not in json.dumps(moved.model(version["id"]))
    finally:
        moved.close()
    db = sqlite3.connect(tmp_path / "container-volume/model-registry.sqlite3")
    db.execute("PRAGMA user_version=999")
    db.close()
    with pytest.raises(ValueError, match="Unsupported"):
        Registry(tmp_path / "container-volume")


def test_undeveloped_target_is_explicit_and_cannot_become_ready(registry):
    version = registered(registry, declaration=descriptor(targets=["future-robot-v1"]))
    deploy = deployment(registry, version)
    passed(registry, version, deploy)
    model = registry.model(version["id"], consumer_runtime_identity=RUNTIME)
    assert model["unsupported_targets"] == ["future-robot-v1"] and model["supported_targets"] == []
    assert model["status"] == "UNVERIFIED"


@pytest.fixture
def api(registry):
    app, calls = FastAPI(), []
    def execute(version_id, deployment_id, *, idempotency_key=None):
        calls.append((version_id, deployment_id, idempotency_key))
        return {"id": "job_test", "status": "queued"}
    mount_model_registry_api(app, registry, validate=execute, current_identity=lambda: RUNTIME)
    with TestClient(app) as client:
        yield client, calls


def test_api_async_callback_is_only_validation_write_entry(api, registry):
    client, calls = api
    family = client.post("/api/model-registry/families", json={"name": "Public"}).json()
    response = client.post(f"/api/model-registry/families/{family['id']}/versions",
                           json={"name": "r1", "descriptor": descriptor(), "expected_revision": 1})
    assert response.status_code == 201
    version = response.json()
    deploy = deployment(registry, version)
    route = f"/api/model-registry/versions/{version['id']}/validate"
    spoofed = client.post(route, json={"deployment_id": deploy["id"], "passed": True})
    assert spoofed.status_code == 422 and not calls
    queued = client.post(route, json={"deployment_id": deploy["id"]}, headers={"Idempotency-Key": "test-key"})
    assert queued.status_code == 202 and queued.json()["status"] == "queued"
    assert calls == [(version["id"], deploy["id"], "test-key")]
    assert registry.latest_validation(version["id"]) is None
    assert client.get(f"/api/model-registry/versions/{version['id']}").json()["status"] == "UNVERIFIED"
    passed(registry, version, deploy)
    assert client.get(f"/api/model-registry/versions/{version['id']}").json()["status"] == "READY"
    assert client.get("/api/model-registry/versions").json()["items"][0]["status"] == "READY"
    assert client.get("/api/model-registry/capabilities").json()["lifecycle"] == "archive_only"
    assert client.delete(f"/api/model-registry/families/{family['id']}").status_code == 405


@pytest.mark.parametrize("changes", [
    {"algorithm": "external-custom"}, {"algorithm": "pi05"}, {"algorithm": " pi05-libero "},
    {"prediction_horizon": True}, {"execution_horizon": "2"}, {"execution_horizon": 9},
    {"weights_sha256": "A" * 64}, {"release_id": " "}, {"algorithm": "a" * 129},
    {"targets": ["libero-panda-osc-v1"] * 2}, {"targets": []}, {"targets": ["../target"]},
    {"weights_attestation": "verified"}, {"status": "READY"},
    {"provenance": {"secret": "not supported"}}, {"provenance": {"source": "x" * 1001}},
])
def test_strict_descriptor_inputs_reject_before_registration(api, registry, changes):
    client, _ = api
    family = registry.create_family("Strict")
    response = client.post(f"/api/model-registry/families/{family['id']}/versions",
                           json={"name": "No", "descriptor": descriptor(**changes), "expected_revision": 1})
    assert response.status_code == 422, response.text
    assert registry.get_family(family["id"])["revision"] == 1
    assert registry.list_versions()["total"] == 0


@pytest.mark.parametrize("endpoint", ["https://127.0.0.1:8000", "http://example.org:8000", "http://127.0.0.1",
    "http://127.0.0.1:8000?token=secret", "http://user:secret@127.0.0.1:8000", "http://127.0.0.1:0",
    "http://127.0.0.1:8000#secret", "http://127.0.0.1:8000/ path", "http://[::1%eth0]:8000"])
def test_only_bounded_loopback_deployments_without_credentials(api, registry, endpoint):
    client, _ = api
    version = registered(registry)
    response = client.post(f"/api/model-registry/versions/{version['id']}/deployments",
                           json={"endpoint_url": endpoint, "expected_revision": 0})
    assert response.status_code == 422, response.text
    assert registry.latest_deployment(version["id"]) is None


def test_secret_values_and_validation_wrong_version_are_rejected(api, registry, monkeypatch):
    client, calls = api
    version = registered(registry)
    route = f"/api/model-registry/versions/{version['id']}/deployments"
    for extra in [{"token": "secret"}, {"auth_env_var": "bearer secret"}]:
        assert client.post(route, json={"endpoint_url": "http://localhost:8000", "expected_revision": 0,
                                       **extra}).status_code == 422
    monkeypatch.setenv("MODEL_SERVICE_TOKEN", "never-persist-this-secret")
    deploy = deployment(registry, version)
    assert "never-persist" not in json.dumps(deploy)
    another = registered(registry)
    response = client.post(f"/api/model-registry/versions/{another['id']}/validate",
                           json={"deployment_id": deploy["id"]})
    assert response.status_code == 409 and not calls
    with pytest.raises(HTTPException):
        registry.record_validation(another["id"], deploy["id"], consumer_runtime_identity=RUNTIME,
                                   passed=True, checks={"synthetic": True})


@pytest.mark.parametrize("query", [{"page": 0}, {"page": 1000001}, {"page_size": 101}, {"q": "x" * 201}])
def test_api_bounds(api, query):
    assert api[0].get("/api/model-registry/versions", params=query).status_code == 422


def test_body_budget_and_validation_service_unavailable(registry):
    app = FastAPI()
    mount_model_registry_api(app, registry)
    version = registered(registry)
    deploy = deployment(registry, version)
    with TestClient(app) as client:
        assert client.post("/api/model-registry/families", json={"name": "x" * 65536}).status_code == 413
        response = client.post(f"/api/model-registry/versions/{version['id']}/validate",
                               json={"deployment_id": deploy["id"]})
        assert response.status_code == 503
        assert registry.latest_validation(version["id"]) is None


@pytest.mark.parametrize("damaged", ["changed", "malformed", "oversized"])
def test_corrupt_stored_descriptor_cannot_reuse_ready_evidence(registry, damaged):
    version = registered(registry)
    deploy = deployment(registry, version)
    passed(registry, version, deploy)
    payload = json.dumps(descriptor(release_id="tampered")) if damaged == "changed" else ("{" if damaged == "malformed" else "x" * 16385)
    # Simulate out-of-band storage corruption, bypassing normal immutable writes.
    with sqlite3.connect(registry.path) as raw:
        raw.execute("DROP TRIGGER immutable_version")
        raw.execute("UPDATE versions SET descriptor=? WHERE id=?", (payload, version["id"]))
    for read in [lambda: registry.get_version(version["id"]),
                 lambda: registry.model(version["id"], consumer_runtime_identity=RUNTIME),
                 lambda: registry.list_versions()]:
        with pytest.raises(HTTPException, match="storage is corrupt") as error:
            read()
        assert error.value.status_code == 409
    with sqlite3.connect(registry.path) as raw:
        assert raw.execute("SELECT descriptor,content_sha256 FROM versions WHERE id=?",
                           (version["id"],)).fetchone() == (payload, version["content_sha256"])


@pytest.mark.parametrize("endpoint", ["http://127.0.0.1:9999", "http://example.org:8000"])
def test_corrupt_stored_deployment_cannot_reuse_ready_evidence(registry, endpoint):
    version = registered(registry)
    deploy = deployment(registry, version)
    passed(registry, version, deploy)
    with sqlite3.connect(registry.path) as raw:
        raw.execute("DROP TRIGGER immutable_deployment")
        raw.execute("UPDATE deployments SET endpoint_url=? WHERE id=?", (endpoint, deploy["id"]))
    for read in [lambda: registry.get_deployment(deploy["id"]),
                 lambda: registry.latest_deployment(version["id"]),
                 lambda: registry.list_deployments(version["id"]),
                 lambda: registry.model(version["id"], consumer_runtime_identity=RUNTIME)]:
        with pytest.raises(HTTPException, match="storage is corrupt") as error:
            read()
        assert error.value.status_code == 409
    with sqlite3.connect(registry.path) as raw:
        assert raw.execute("SELECT endpoint_url,content_sha256 FROM deployments WHERE id=?",
                           (deploy["id"],)).fetchone() == (endpoint, deploy["content_sha256"])


def test_algorithm_filter_pages_matching_families_and_empty_families_only(api, registry):
    from local_platform.vla.catalog import MODELS
    client, _ = api
    empty = registry.create_family("Unassigned empty family")
    versions = {algorithm: registered(registry, declaration=descriptor(algorithm=algorithm))
                for algorithm in MODELS}
    pi = versions["pi05-libero"]
    mixed = registry.create_version(pi["family_id"], name="OFT in mixed family",
        descriptor=descriptor(algorithm="oft-libero10"), expected_revision=2)
    for algorithm in MODELS:
        expected = {empty["id"], versions[algorithm]["family_id"]}
        if algorithm == "oft-libero10":
            expected.add(mixed["family_id"])
        page = client.get("/api/model-registry/families", params={"algorithm": algorithm, "page_size": 1}).json()
        assert page["total"] == len(expected) and page["pages"] == len(expected)
        found = set()
        for number in range(1, page["pages"] + 1):
            found.update(row["id"] for row in client.get("/api/model-registry/families",
                params={"algorithm": algorithm, "page_size": 1, "page": number}).json()["items"])
        assert found == expected
        selected = client.get("/api/model-registry/versions", params={"algorithm": algorithm}).json()
        assert all(row["algorithm"] == algorithm for row in selected["items"])
    path = f"/api/model-registry/families/{pi['family_id']}/versions"
    assert [row["id"] for row in client.get(path, params={"algorithm": "pi05-libero"}).json()["items"]] == [pi["id"]]
    assert [row["id"] for row in client.get(path, params={"algorithm": "oft-libero10"}).json()["items"]] == [mixed["id"]]
    for route in ["/api/model-registry/families", "/api/model-registry/versions", path]:
        assert client.get(route, params={"algorithm": "unregistered-model"}).status_code == 422
    assert set(client.get("/api/model-registry/capabilities").json()["supported_algorithms"]) == set(MODELS)
    assert set(client.get("/api/model-registry/capabilities").json()["descriptor_schema"]["properties"]["algorithm"]["enum"]) == set(MODELS)
