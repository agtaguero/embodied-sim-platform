"""Registration boundaries use tiny test artifacts, never production fallback models."""
import copy
import hashlib
import json
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from local_platform.model_control import ModelControl, atomic_json, digest
from local_platform.server import Manager, create_app
from local_platform.vla import control as module
from local_platform.vla.artifacts import validate_installation
from local_platform.vla import artifacts
from local_platform.vla.catalog import MODELS
from local_platform.vla.profile import protocol
from local_platform.runners.libero import TASK_IDS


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


def test_duplicate_validation_and_cancellation_share_one_registry_barrier(installation, tmp_path, monkeypatch):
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
    models = ModelControl(model_dir, lambda _: pytest.fail("cancelled queued validation launched a process"))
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
    with TestClient(create_app(tmp_path / "service")) as client:
        result = client.get("/api/models/pretrained")
        assert result.status_code == 200
        rows = result.json()["items"]
        assert {row["key"] for row in rows} == set(MODELS)
        assert all(row["status"] == "NOT_INSTALLED" and row["model_id"] is None for row in rows)
        assert client.post("/api/models/pretrained/not-registered/validate").status_code == 404
        assert client.post("/api/models/pretrained/pi05-libero/validate").status_code == 409
        assert client.get("/api/models").json()["items"] == []


def test_shared_protocol_rejects_cases_outside_native_reference_states():
    assert protocol(TASK_IDS[0], 49, 1)["initial_state_indices"] == [49]
    with pytest.raises(ValueError):
        protocol(TASK_IDS[0], 49, 2)
    with pytest.raises(ValueError):
        protocol("unregistered-task")


def test_same_algorithm_bilateral_checkpoint_cannot_enter_single_arm_lifecycle(installation, tmp_path, monkeypatch):
    directory, _ = installation
    fixture_dir = tmp_path / ".local-data/vla-fixtures"
    fixture_dir.mkdir(parents=True)
    (fixture_dir / "libero10-task0-init0.npz").write_bytes(b"unit-only fixture")
    (fixture_dir / "libero10-task0-init0.json").write_text("{}")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "paths", lambda key: {"checkpoint_dir": directory, "source_path": tmp_path / "source"})
    monkeypatch.setattr(module, "verify_source", lambda *_: None)
    monkeypatch.setattr(module, "runtime_identity", lambda _: {"python": "test-no-launch", "versions": {}})
    models = ModelControl(tmp_path, lambda _: pytest.fail("No subprocess is owned by this fixture"))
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
        catalog = models.pretrained.catalog()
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
