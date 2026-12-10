"""Registration boundaries use tiny test artifacts, never production fallback models."""
from local_platform.vla.installation_catalog import catalog as installation_catalog
import copy
import hashlib
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from local_platform.models.control import ModelControl
from local_platform.native.serde import atomic_json, digest
from local_platform.app.factory import create_app
from local_platform.vla import control as module
from local_platform.vla.artifacts import validate_installation
from local_platform.vla import artifacts
from local_platform.vla.catalog import MODELS
from local_platform.integration.native_profile import protocol
from local_platform.runners.libero import TASK_IDS
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def installation(tmp_path, monkeypatch):
    directory = tmp_path / "checkpoint"
    directory.mkdir()
    weights = b"test artifact identity, not a model"
    (directory / "part.bin").write_bytes(weights)
    record = {"algorithm": "pi05-libero", "repository": "test-fixture", "revision": "fixed-objects",
              "source_revision": "a" * 40, "files": [{"path": "part.bin", "size_bytes": len(weights),
              "sha256": hashlib.sha256(weights).hexdigest()}]}
    atomic_json(directory / "installation.json", record)
    # Only this boundary fixture substitutes the model's expected file set;
    # production registrations always use the complete official release contract.
    monkeypatch.setattr(artifacts, "expected_installation", lambda key: {
        "repository": "test-fixture", "revision": "fixed-objects", "source_revision": "a" * 40,
        "files": {"part.bin"}})
    return directory, record


def test_installation_checks_content_and_never_trusts_size_only(installation):
    directory, record = installation
    _, identity = validate_installation(directory, "pi05-libero", verify_bytes=True)
    assert identity == digest(record["files"])
    (directory / "part.bin").write_bytes(b"x" * record["files"][0]["size_bytes"])
    with pytest.raises(ValueError, match="content changed"):
        validate_installation(directory, "pi05-libero", verify_bytes=True)


@pytest.mark.parametrize("change", [
    lambda x: x.update(algorithm="arbitrary-code"),
    lambda x: x.update(source_revision="moving-branch"),
    lambda x: x.update(files=[]),
    lambda x: x["files"].append(copy.deepcopy(x["files"][0])),
    lambda x: x["files"][0].update(path="../outside"),
    lambda x: x["files"][0].update(path="/etc/passwd"),
    lambda x: x["files"][0].update(sha256="z" * 64),
    lambda x: x["files"][0].update(size_bytes=True),
])
def test_invalid_installation_cannot_enter_registry(installation, change):
    directory, record = installation
    change(record)
    atomic_json(directory / "installation.json", record)
    with pytest.raises(ValueError):
        validate_installation(directory, "pi05-libero")


def test_checkpoint_symlink_cannot_reach_an_unlisted_file(installation, tmp_path):
    directory, record = installation
    path = directory / "part.bin"
    path.rename(tmp_path / "outside")
    path.symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="regular owned"):
        validate_installation(directory, "pi05-libero")


def test_duplicate_validation_and_cancellation_share_one_registry_barrier(installation, tmp_path, monkeypatch, execution_capacity):
    directory, _ = installation
    fixture_dir = tmp_path / ".local-data/vla-fixtures"
    fixture_dir.mkdir(parents=True)
    (fixture_dir / "libero10-task0-init0.npz").write_bytes(b"unit-only fixture")
    (fixture_dir / "libero10-task0-init0.json").write_text('{}')
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "paths", lambda key: {"checkpoint_dir": directory, "source_path": tmp_path / "source"})
    monkeypatch.setattr(module, "verify_source", lambda *_: None)
    monkeypatch.setattr(module, "runtime_identity", lambda _: {"python": "test-no-launch", "versions": {}})
    model_dir = tmp_path / "registry"
    model_dir.mkdir()
    models = ModelControl(model_dir, lambda _: pytest.fail("cancelled queued validation launched a process"), execution_capacity)
    try:
        first = models.pretrained.submit("pi05-libero")
        assert first["status"] == "VALIDATING" and first["validation"] is None
        assert models.pretrained.submit("pi05-libero")["id"] == first["id"]
        assert len(models.list()) == 1
        with pytest.raises(HTTPException):
            models.evaluation_binding(first["id"])
        models.pretrained.cancel(first["id"])
        models.pretrained.execute(first["id"])
        assert models.model(first["id"])["status"] == "REJECTED"
        # Late publication cannot undo the cancellation barrier.
        models.pretrained._update(first["id"], status="READY", validation={"valid": True})
        assert models.model(first["id"])["status"] == "REJECTED"
        second = models.pretrained.submit("pi05-libero")
        assert second["id"] != first["id"]
        models.close()
        assert models.model(second["id"])["status"] == "REJECTED"
    finally:
        models.close()


def test_public_catalog_does_not_import_model_code_or_claim_downloaded_is_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "paths", lambda key: {"checkpoint_dir": tmp_path / key})
    with authenticated_client(create_app(tmp_path / "service")) as client:
        result = client.get("/api/models/pretrained")
        assert result.status_code == 200
        rows = result.json()["items"]
        assert {row["key"] for row in rows} == set(MODELS)
        assert all(row["status"] == "NOT_INSTALLED" and row["model_id"] is None for row in rows)
        assert all(row["installation_status"] == "NOT_INSTALLED"
                   and row["installation_error"] is None
                   and row["validation_stage"] is None
                   and row["validation_created_at"] is None
                   and row["validated_installation_matches"] is None for row in rows)
        assert client.post("/api/models/pretrained/not-registered/validate").status_code == 404
        assert client.post("/api/models/pretrained/pi05-libero/validate").status_code == 409
        assert client.get("/api/models").json()["items"] == []


def test_shared_protocol_rejects_cases_outside_native_reference_states():
    assert protocol(TASK_IDS[0], 49, 1)["initial_state_indices"] == [49]
    with pytest.raises(ValueError):
        protocol(TASK_IDS[0], 49, 2)
    with pytest.raises(ValueError):
        protocol("unregistered-task")


def test_api_preserves_historical_forward_when_local_runtime_changes(installation, tmp_path, monkeypatch):
    from local_platform.vla import catalog
    directory, record = installation
    key, identifier = "pi05-libero", "a" * 16
    paths = lambda algo: {"checkpoint_dir": directory if algo == key else tmp_path / algo}
    monkeypatch.setattr(module, "paths", paths)
    monkeypatch.setattr(catalog, "paths", paths)
    runtime = {"python": "/local/env/bin/python", "code_sha256": "c" * 64, "versions": {"numpy": "1"}}
    clock, probes = [0], []
    monkeypatch.setattr("local_platform.models.control.monotonic", lambda: clock[0])
    def probe(algorithm):
        probes.append(algorithm)
        return runtime.copy()
    monkeypatch.setattr(module, "runtime_identity", probe)
    app = create_app(tmp_path / "service")
    models = app.state.manager.models
    manifest = {"id": identifier, "algorithm": key, "model_kind": "vision_language_action",
                "name": "fixture", "runtime": runtime.copy(), "installation_sha256": digest(record),
                "weights_sha256": digest(record["files"])}
    folder = models.directory / "models" / identifier
    folder.mkdir(parents=True)
    atomic_json(folder / "manifest.json", manifest)
    report = {"valid": True}
    atomic_json(folder / "validation.json", report)
    history = dict(manifest, status="READY", validation=report, validation_stage="complete", manifest_sha256=digest(manifest))
    models._save("models", history)
    with authenticated_client(app) as client:
        for status in ("READY", "BLOCKED"):
            if status == "BLOCKED":
                runtime["python"] = "/new/env/bin/python"
                assert probes == [key]
                # Display polls share one snapshot. Admission must see the change immediately.
                with pytest.raises(HTTPException):
                    models.pretrained_binding(identifier)
                clock[0] += 30
            item = next(row for row in client.get("/api/models/pretrained").json()["items"] if row["key"] == key)
            listed, = client.get("/api/models").json()["items"]
            detail = client.get("/api/models/" + identifier).json()
            assert item["status"] == listed["status"] == detail["status"] == status
            assert item["model_id"] == identifier and item["validation_stage"] == "complete"
            assert item["validated_installation_matches"] and item["qualified_status"] == "READY"
        with pytest.raises(HTTPException) as failure:
            models.pretrained_binding(identifier)
        assert failure.value.status_code == 409 and failure.value.detail == detail["error"] == item["error"]
        assert client.get(f"/api/models/{identifier}/artifacts/validation.json").json() == {"valid": True}
        assert models._get("models", identifier) == history


def catalog_fixture(installation, monkeypatch, status="READY", stage="complete"):
    directory, record = installation
    model = {"id": "current-validation", "algorithm": "pi05-libero", "status": status,
             "model_kind": "vision_language_action", "installation_sha256": digest(record),
             "weights_sha256": digest(record["files"]), "validation_stage": stage,
             "created_at": "2026-11-03T00:00:00Z", "error": None}
    registry = module.PretrainedControl(SimpleNamespace(list=lambda: [model]), threading.Lock())
    monkeypatch.setattr(module, "MODELS", {"pi05-libero": MODELS["pi05-libero"]})
    monkeypatch.setattr(module, "paths", lambda key: {"checkpoint_dir": directory})
    monkeypatch.setattr(module, "runtime_identity", lambda *_: pytest.fail("Catalog must not probe runtimes"))
    monkeypatch.setattr(module, "verify_source", lambda *_: pytest.fail("Catalog must not probe source"))
    monkeypatch.setattr(artifacts, "file_sha256", lambda *_: pytest.fail("Catalog must not scan checkpoint bytes"))
    return registry, model


def test_verified_installation_remains_selectable_during_another_forward(installation, monkeypatch):
    registry, ready = catalog_fixture(installation, monkeypatch, "READY", "complete")
    active = {**ready, "id": "second", "status": "VALIDATING", "validation_stage": "queued"}
    monkeypatch.setattr(registry.models, "list", lambda: [active, ready])
    item = installation_catalog(registry)[0]
    assert item["model_id"] == "second" and item["ready_model_id"] == ready["id"]
    active["status"] = "REJECTED"
    assert installation_catalog(registry)[0]["model_id"] == ready["id"]


@pytest.mark.parametrize("status,stage", [
    ("READY", "complete"), ("VALIDATING", "queued"), ("VALIDATING", "checkpoint_forward"),
    ("REJECTED", "failed"), ("REJECTED", "cancelled"),
])
def test_catalog_separates_installation_from_current_validation(installation, monkeypatch, status, stage):
    registry, model = catalog_fixture(installation, monkeypatch, status, stage)
    if status == "REJECTED":
        model["error"] = "Frozen validation attempt failed or was cancelled"
    row = installation_catalog(registry)[0]
    assert row["installation_status"] == "INSTALLED" and row["installation_error"] is None
    assert row["validated_installation_matches"] is True
    assert row["status"] == status and row["validation_stage"] == stage
    assert row["error"] == model["error"]
    assert row["validation_created_at"] == model["created_at"]
    assert row["model_id"] == model["id"]


@pytest.mark.parametrize("field", ["installation_sha256", "weights_sha256"])
@pytest.mark.parametrize("value", [None, "0" * 64])
def test_catalog_requires_both_current_installation_identities(installation, monkeypatch, field, value):
    registry, model = catalog_fixture(installation, monkeypatch)
    model[field] = value
    original = copy.deepcopy(model)
    row = installation_catalog(registry)[0]
    assert row["installation_status"] == "INSTALLED" and row["installation_error"] is None
    assert row["status"] == "INSTALLED" and row["validated_installation_matches"] is False
    assert "重新验证" in row["error"]
    assert row["model_id"] == model["id"] and model == original


def test_complete_replacement_installation_cannot_inherit_ready(installation, monkeypatch):
    registry, model = catalog_fixture(installation, monkeypatch)
    directory, record = installation
    assert installation_catalog(registry)[0]["status"] == "READY"
    # A coherent, complete replacement still requires a new forward validation.
    replacement = b"another legitimate but unverified installation"
    (directory / "part.bin").write_bytes(replacement)
    record["files"][0].update(size_bytes=len(replacement), sha256=hashlib.sha256(replacement).hexdigest())
    atomic_json(directory / "installation.json", record)
    row = installation_catalog(registry)[0]
    assert row["installation_status"] == row["status"] == "INSTALLED"
    assert row["validated_installation_matches"] is False
    assert row["model_id"] == model["id"] and model["status"] == "READY"


def test_validation_of_old_installation_remains_visible_and_cancellable(installation, tmp_path, monkeypatch, execution_capacity):
    _, model = catalog_fixture(installation, monkeypatch, "VALIDATING", "queued")
    model["weights_sha256"] = "0" * 64
    models = ModelControl(tmp_path, lambda *_: pytest.fail("No validation process was launched"), execution_capacity)
    try:
        models._save("models", model)
        row = installation_catalog(models.pretrained)[0]
        assert row["status"] == "VALIDATING" and row["validated_installation_matches"] is False
        assert row["validation_stage"] == "queued" and "停止旧验证" in row["error"]
        models.pretrained.cancel(row["model_id"])
        assert models.model(model["id"])["validation_stage"] == "cancelled"
        assert installation_catalog(models.pretrained)[0]["status"] == "INSTALLED"
    finally:
        models.close()
        models.db.close()


def test_missing_installation_retains_active_attempt_without_claiming_ready(installation, monkeypatch):
    registry, model = catalog_fixture(installation, monkeypatch, "VALIDATING", "checkpoint_forward")
    (installation[0] / "installation.json").unlink()
    row = installation_catalog(registry)[0]
    assert row["installation_status"] == "NOT_INSTALLED"
    assert row["validated_installation_matches"] is None
    assert row["status"] == "VALIDATING" and row["model_id"] == model["id"]
    assert "不代表当前安装可用" in row["error"]


def test_same_algorithm_bilateral_checkpoint_cannot_enter_single_arm_lifecycle(installation, tmp_path, monkeypatch, execution_capacity):
    directory, _ = installation
    fixture_dir = tmp_path / ".local-data/vla-fixtures"
    fixture_dir.mkdir(parents=True)
    (fixture_dir / "libero10-task0-init0.npz").write_bytes(b"unit-only fixture")
    (fixture_dir / "libero10-task0-init0.json").write_text("{}")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "paths", lambda key: {"checkpoint_dir": directory, "source_path": tmp_path / "source"})
    monkeypatch.setattr(module, "verify_source", lambda *_: None)
    monkeypatch.setattr(module, "runtime_identity", lambda _: {"python": "test-no-launch", "versions": {}})
    models = ModelControl(tmp_path, lambda _: pytest.fail("No subprocess is owned by this fixture"), execution_capacity)
    bilateral = {"id": "a" * 16, "algorithm": "pi05-libero", "status": "VALIDATING",
                 "model_kind": "vision_language_action", "execution_profile": "robotwin-aloha-agilex-joint.v1",
                 "io_profile_id": "robotwin-aloha-agilex-joint.v1", "benchmark_id": "robotwin"}
    models._save("models", bilateral)
    try:
        registered = models.pretrained.submit("pi05-libero")
        assert registered["id"] != bilateral["id"]
        assert registered["execution_profile"] == "libero-raw-two-camera-v1"
        assert models.pretrained.submit("pi05-libero")["id"] == registered["id"]
        models._save("models", bilateral)  # Latest π0.5 row belongs to another profile.
        catalog = installation_catalog(models.pretrained)
        assert len(catalog) == 3
        assert next(item for item in catalog if item["key"] == "pi05-libero")["model_id"] == registered["id"]
        for operation in (models.pretrained.cancel, models.pretrained.execute):
            with pytest.raises(HTTPException) as failure:
                operation(bilateral["id"])
            assert failure.value.status_code == 409
        with pytest.raises(HTTPException):
            models.pretrained._update(bilateral["id"], status="READY")
        with pytest.raises(ValueError, match="双臂"):
            module.evaluation_protocol(bilateral)
        models.pretrained.close()
        assert models.model(registered["id"])["status"] == "REJECTED"
        assert models.model(bilateral["id"]) == bilateral
    finally:
        models.close()
        models.db.close()
