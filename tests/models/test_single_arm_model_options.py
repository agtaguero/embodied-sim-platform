"""Persisted discovery fixtures test routing, never model qualification."""

import pytest
from tests.resources.test_resource_evaluation_service import register_fixture_checkpoint


BILATERAL_PROFILE = "robotwin-aloha-agilex-joint.v1"
SINGLE_ARM_PROFILE = "libero-raw-two-camera-v1"


@pytest.fixture(params=["execution_profile", "io_profile_id", "both"])
def model_records(request):
    single = {"id": "single-arm", "name": "Single arm fixture", "algorithm": "pi05-libero",
              "model_kind": "vision_language_action", "status": "READY",
              "execution_profile": SINGLE_ARM_PROFILE, "io_profile_id": SINGLE_ARM_PROFILE}
    bilateral = {**single, "id": "bilateral", "name": "Bilateral fixture"}
    fields = ("execution_profile", "io_profile_id") if request.param == "both" else (request.param,)
    for field in fields:
        bilateral[field] = BILATERAL_PROFILE
    legacy = {key: value for key, value in single.items()
              if key not in {"execution_profile", "io_profile_id"}}
    legacy.update(id="legacy-single-arm", name="Legacy single arm fixture")
    external = {**single, "id": "external", "name": "External fixture",
                "model_kind": "external_policy_v2", "algorithm": "pi05-libero",
                "execution_profile": "external-provider-v2", "io_profile_id": "robot-observation-v1"}
    return [single, bilateral, legacy, external]


def save_models(manager, records):
    for record in records:
        if record["id"] in {"single-arm", "legacy-single-arm"}:
            register_fixture_checkpoint(manager.models, record)
        else:
            manager.models._save("models", record)


def assert_model_options(items, records, *, external_supported):
    models = {item["id"]: item for item in items}
    assert "bilateral" not in models
    for identifier in ("single-arm", "legacy-single-arm"):
        assert identifier in models
        original = next(record for record in records if record["id"] == identifier)
        for field in ("algorithm", "execution_profile", "io_profile_id"):
            assert field in models[identifier]
            assert models[identifier][field] == original.get(field)
    assert ("external" in models) is external_supported
    if external_supported:
        external = next(record for record in records if record["id"] == "external")
        for field in ("algorithm", "model_kind", "execution_profile", "io_profile_id"):
            assert models["external"][field] == external[field]


def test_resource_options_exclude_bilateral_profile(resource_evaluation_service_setup, model_records):
    _, manager, client, _, _, _, _ = resource_evaluation_service_setup
    save_models(manager, model_records)
    manager.models._save("models", {**model_records[0], "id": "missing-qualification"})
    response = client.get("/api/resource-evaluation/options")
    assert response.status_code == 200, response.text
    assert_model_options(response.json()["models"], model_records, external_supported=False)
    assert "missing-qualification" not in {row["id"] for row in response.json()["models"]}
