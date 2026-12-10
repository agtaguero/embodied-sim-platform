"""Current model report exports are bounded and tied to registered manifests."""
import json
import pytest
from fastapi import HTTPException
from local_platform.native.serde import digest
from local_platform.app.factory import create_app
from tests.control_plane.authenticated import authenticated_client


@pytest.mark.parametrize("family", ["robotwin", "robocasa", "vla"])
def test_local_qualification_key_recovers_the_original_registration(tmp_path, monkeypatch, family):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from local_platform.app.model_api import mount_model_api
    from local_platform.models.control import ModelControl
    from local_platform.robocasa_execution.model_registry import RoboCasaModelRegistry
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry
    from local_platform.vla.catalog import owns_model, IO_PROFILE

    key = {"Idempotency-Key": "local-qualification"}
    route = ("/api/models/pretrained/pi05-libero/validate" if family == "vla"
             else f"/api/native-models/{family}/validate")
    for restart in (False, True):
        models = ModelControl(tmp_path, None, None)
        manager = SimpleNamespace(models=models, directory=tmp_path, compute_lock=None)
        twin, casa = RoboTwinModelRegistry(manager), RoboCasaModelRegistry(manager)
        try:
            if family != "vla":
                def missing():
                    raise ValueError("No native installation in this private test")
                monkeypatch.setattr(twin if family == "robotwin" else casa, "_config", missing)
            elif not restart:
                pending = dict(id="0123456789abcdef", name="test", algorithm="pi05-libero",
                               model_kind="vision_language_action", execution_profile=IO_PROFILE, status="VALIDATING")
                assert owns_model(pending)
                models._save("models", pending)
            app = FastAPI()
            mount_model_api(app, manager, twin, casa)
            with TestClient(app) as client:
                answer = client.post(route, headers=key, json={"name": "first"})
                assert answer.status_code == 202, answer.text
                if not restart:
                    identifier = answer.json()["id"]
                    if family == "vla":
                        models._save("models", dict(answer.json(), status="REJECTED"))
                else:
                    assert answer.json()["id"] == identifier and len(models.list()) == 1
                    changed = ("/api/models/pretrained/oft-libero10/validate" if family == "vla" else route)
                    conflict = client.post(changed, headers=key, json={"name": "different"})
                    assert conflict.status_code == 409 and conflict.headers["Idempotency-Status"] == "terminal"
        finally:
            models.db.close()


def registered_fixture(manager, key, status="READY"):
    manifest = {"id": "report-fixture", "name": "Explicit test-only model metadata",
        "algorithm": key, "model_kind": "vision_language_action", "weights_sha256": "b" * 64}
    model = dict(manifest, status=status, manifest_sha256=digest(manifest), validation={"valid": True})
    folder = manager.directory / "models" / model["id"]
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    (folder / "validation.json").write_text(json.dumps(model["validation"]))
    manager.models._save("models", model)
    return model, folder


@pytest.mark.parametrize("key", ["pi05-libero", "groot17-libero10", "oft-libero10"])
def test_current_report_exports_reject_changed_files_and_unlisted_paths(tmp_path, key):
    with authenticated_client(create_app(tmp_path)) as client:
        model, folder = registered_fixture(client.app.state.manager, key)
        prefix = f"/api/models/{model['id']}/artifacts/"
        assert client.get(prefix + "manifest.json").json()["id"] == model["id"]
        assert client.get(prefix + "validation.json").json()["valid"] is True
        assert client.get(prefix + "weights.safetensors").status_code == 404
        assert client.get(prefix + "private.json").status_code == 404
        (folder / "manifest.json").write_text("{}")
        assert client.get(prefix + "manifest.json").status_code == 409
        for changed in ('{"valid": false}', '{'):
            (folder / "validation.json").write_text(changed)
            assert client.get(prefix + "validation.json").status_code == 409
        (folder / "validation.json").unlink()
        (folder / "validation.json").symlink_to(tmp_path / "models.sqlite3")
        assert client.get(prefix + "validation.json").status_code == 404


def test_rejected_model_cannot_export_or_evaluate(tmp_path):
    with authenticated_client(create_app(tmp_path)) as client:
        manager = client.app.state.manager
        model, _ = registered_fixture(manager, "pi05-libero", status="REJECTED")
        assert client.get(f"/api/models/{model['id']}/artifacts/manifest.json").status_code == 404
        with pytest.raises(HTTPException) as error:
            manager.models.evaluation_binding(model["id"])
        assert error.value.status_code == 409


@pytest.mark.parametrize("method,path", [
    ("get", "/api/trainings"), ("post", "/api/trainings"),
    ("get", "/api/datasets/dataset-retired/training-options"),
    ("get", "/api/training/jobs"), ("post", "/api/training/jobs"),
    ("get", "/api/training/jobs/retired"), ("post", "/api/training/jobs/retired/cancel"),
    ("post", "/api/models"),
])
def test_retired_entries_do_not_load_or_register_algorithms(tmp_path, method, path):
    with authenticated_client(create_app(tmp_path)) as client:
        assert getattr(client, method)(path).status_code == (405 if method == "post" else 404)
        assert client.get("/api/models").json()["items"] == []


def test_retained_manifest_cache_error_can_be_retried_on_the_same_download(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from local_platform.app.model_api import mount_model_api
    from local_platform.execution_errors import ReplicaCacheStateError

    identifier = "0123456789abcdef"
    record = dict(id=identifier, status="READY", cluster_model_kind="robotwin")
    folder = tmp_path / "models" / identifier
    folder.mkdir(parents=True)
    proof = {"model": record}
    available = False
    def retained(model, qualification):
        assert model == record and qualification == proof
        if not available:
            raise ReplicaCacheStateError("replica index unavailable")
        return b'{"family":"robotwin"}'

    facade = SimpleNamespace(artifact_binding=lambda _: (proof, folder), retained_native_manifest=retained)
    manager = SimpleNamespace(directory=tmp_path, models=SimpleNamespace(model=lambda _: record),
                              cluster_execution=SimpleNamespace(model_qualifications=facade))
    app = FastAPI()
    mount_model_api(app, manager, None, None)
    with TestClient(app) as client:
        url = f"/api/models/{identifier}/artifacts/manifest.json"
        failed = client.get(url)
        assert failed.status_code == 503 and failed.headers["Retry-After"] == "2"
        available = True
        recovered = client.get(url)
        assert recovered.status_code == 200 and recovered.json() == {"family": "robotwin"}
