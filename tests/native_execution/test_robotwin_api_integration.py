"""Control-plane integration only: no simulator or real model qualification."""
from fastapi import HTTPException
import pytest

from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def app(tmp_path):
    value = create_app(tmp_path)
    yield value
    for connection in (value.state.manager.store.db, value.state.manager.models.db,
                       value.state.resources.repository.db, value.state.data_assets.repository.db):
        connection.close()


def test_actual_app_mounts_metadata_only_robotwin_routes(app, monkeypatch):
    service = app.state.robotwin_serial_execution
    assert service is app.state.manager.robotwin_serial_execution
    assert service.registry is app.state.robotwin_models

    def forbidden(*args, **kwargs):
        pytest.fail("A read-only request must not launch native/model processes")

    monkeypatch.setattr(service, "freeze", forbidden)
    monkeypatch.setattr(service.registry, "submit", forbidden)
    with authenticated_client(app) as client:
        response = client.get("/api/robotwin-serial-executions/options")
        assert response.status_code == 200
        options = response.json()
        assert options["protocol_ids"] == ["robotwin-serial-native.v3"]
        assert options["plans"]["items"] == []
        model = options["models"]["items"][0]
        assert model["id"] is None and model["model_ready"] is False
        assert model["status"] != "READY"
        assert options["capacity"]["status"] == "ready"
        assert client.get("/api/robotwin-serial-executions").json()["total"] == 0
        assert client.get("/api/robotwin-serial-executions/missing").status_code == 404
        assert client.get("/api/robotwin-serial-executions/options?limit=101").status_code == 422
    assert not service.registry.thread.is_alive()


def test_restart_recovery_is_owned_by_bilateral_registry(app):
    manager = app.state.manager
    identifier = "1234567890abcdef"
    manager.models._save("models", {"id": identifier, "name": "Interrupted qualification fixture",
        "algorithm": "pi05-libero", "status": "VALIDATING", "model_kind": "vision_language_action",
        "execution_profile": "robotwin-aloha-agilex-joint.v1"})
    with authenticated_client(app) as client:
        model = manager.models.model(identifier)
        assert model["status"] == "BLOCKED"
        assert model["validation_stage"] == "interrupted"
        assert client.get(f"/api/robotwin-executions/models/{identifier}").status_code == 200


def test_legacy_evaluation_rejects_bilateral_before_reading_single_arm_manifest(app):
    manager = app.state.manager
    identifier = "fedcba0987654321"
    manager.models._save("models", {"id": identifier, "name": "READY registry fixture",
        "algorithm": "pi05-libero", "status": "READY", "model_kind": "vision_language_action",
        "execution_profile": "robotwin-aloha-agilex-joint.v1"})
    with pytest.raises(HTTPException) as error:
        manager.models.evaluation_binding(identifier)
    assert error.value.status_code == 409
    assert "双臂" in error.value.detail
    assert not (manager.directory / "models" / identifier / "manifest.json").exists()


def test_versioned_wrapper_exposes_bilateral_versions_and_preserves_current_readiness(app):
    manager, registry = app.state.manager, app.state.robotwin_models
    assert registry.models is manager.models.legacy
    assert manager.models.legacy.robotwin_registry is registry
    identifier = "b" * 16
    original = {"id": identifier, "name": "historical qualification fixture", "algorithm": "pi05-libero",
                "status": "READY", "model_kind": "vision_language_action",
                "execution_profile": "robotwin-aloha-agilex-joint.v1"}
    manager.models._save("models", original)
    # The missing immutable proof blocks this historical row on public reads.
    # The wrapper must delegate the local callback, never the external registry.
    with authenticated_client(app) as client:
        public = client.get("/api/models").json()["items"]
        row = next(model for model in public if model["id"] == identifier)
        assert row["algorithm"] == "pi05-libero"
        assert row["execution_profile"] == "robotwin-aloha-agilex-joint.v1"
        assert row["status"] == "BLOCKED" and row["qualified_status"] == "READY"
        assert client.get(f"/api/models/{identifier}").json() == row
        assert client.get(f"/api/robotwin-executions/models/{identifier}").json() == row
        assert manager.models.legacy._get("models", identifier) == original


def test_public_cancel_dispatches_by_profile_without_rejecting_other_pi05_version(app):
    manager = app.state.manager
    with authenticated_client(app) as client:
        records = [
            {"id": "c" * 16, "algorithm": "pi05-libero", "status": "VALIDATING",
             "model_kind": "vision_language_action", "execution_profile": "robotwin-aloha-agilex-joint.v1"},
            {"id": "d" * 16, "algorithm": "pi05-libero", "status": "VALIDATING",
             "model_kind": "vision_language_action", "io_profile_id": "libero-raw-two-camera-v1"},
        ]
        for record in records:
            manager.models._save("models", record)
        result = client.post(f"/api/models/{records[0]['id']}/cancel-validation")
        assert result.status_code == 200
        assert result.json()["status"] == "BLOCKED"
        assert result.json()["validation_stage"] == "cancelled"
        assert manager.models.model(records[1]["id"]) == records[1]
        result = client.post(f"/api/robotwin-executions/models/{records[1]['id']}/cancel")
        assert result.status_code == 409
        result = client.post(f"/api/models/{records[1]['id']}/cancel-validation")
        assert result.status_code == 200 and result.json()["status"] == "REJECTED"


def test_legacy_evaluation_endpoint_refuses_bilateral_before_queue_or_native_probe(app, monkeypatch):
    manager = app.state.manager
    identifier = "f" * 16
    manager.models._save("models", {"id": identifier, "algorithm": "pi05-libero", "status": "BLOCKED",
        "model_kind": "vision_language_action", "execution_profile": "robotwin-aloha-agilex-joint.v1"})
    monkeypatch.setattr(manager, "submit", lambda *a, **k: pytest.fail("Bilateral model reached single-arm queue"))
    with authenticated_client(app) as client:
        result = client.post("/api/evaluations", json={"model_id": identifier})
        assert result.status_code in {404, 405}


def test_http_validation_rejects_commands_paths_and_invalid_budgets(app):
    with authenticated_client(app) as client:
        for body in ({"name": "x", "command": ["python"]}, {"binding_path": "/tmp/model.json"},
                     {"name": "x" * 121}):
            assert client.post("/api/robotwin-executions/models/validate", json=body).status_code == 422
        for body in ({"candidate_budget": 0}, {"candidate_wall_seconds": 7201},
                     {"wall_seconds": True}, {"resume_seed": 100010}):
            response = client.post("/api/robotwin-serial-executions/x/streams/y/execute", json=body)
            assert response.status_code == 422
        response = client.post("/api/robotwin-serial-executions/preview", json={
            "plan_id": "x", "model_id": "y", "native_source": "/tmp/fixture"})
        assert response.status_code == 422
        assert client.post("/api/robotwin-executions/preview", json={}).status_code == 405
        assert client.post("/api/robotwin-executions/x/streams/y/execute", json={}).status_code == 405
