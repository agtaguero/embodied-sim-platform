"""Persisted discovery fixtures test routing, never model qualification."""
from copy import deepcopy

import pytest

from test_composed_evaluations import setup as composed_setup
from test_generation_workbench import groups, save_task, setup as generation_setup
from test_protocol_execution_service import setup as protocol_setup
from test_resource_evaluation_service import setup as resource_setup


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
                "model_kind": "external_policy_v2", "algorithm": "synthetic-external-policy",
                "execution_profile": "external-provider-v2", "io_profile_id": "robot-observation-v1"}
    return [single, bilateral, legacy, external]


def save_models(manager, records):
    for record in records:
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


def test_generation_options_exclude_bilateral_profile(generation_setup, model_records):
    _, client, resources, _, models, _ = generation_setup
    save_task(resources)
    models.items = deepcopy(model_records)
    response = client.get("/api/generation-capabilities", params={"benchmark_id": "custom"})
    assert response.status_code == 200, response.text
    operation = groups(response.json()["items"][0])["model"][0]
    assert operation["status"] == "available"
    assert_model_options(operation["recorded_ready_models"], model_records, external_supported=False)


def test_protocol_options_exclude_bilateral_profile(protocol_setup, model_records):
    _, manager, _, client, _, _, _ = protocol_setup
    save_models(manager, model_records)
    response = client.get("/api/protocol-executions/options")
    assert response.status_code == 200, response.text
    assert_model_options(response.json()["models"], model_records, external_supported=True)


def test_resource_options_exclude_bilateral_profile(resource_setup, model_records):
    _, manager, client, _, _, _, _ = resource_setup
    save_models(manager, model_records)
    response = client.get("/api/resource-evaluation/options")
    assert response.status_code == 200, response.text
    assert_model_options(response.json()["models"], model_records, external_supported=False)


def test_composed_options_exclude_bilateral_profile(composed_setup, model_records):
    _, manager, _, _, _, client = composed_setup
    save_models(manager, model_records)
    response = client.get("/api/composed-evaluations/options")
    assert response.status_code == 200, response.text
    assert_model_options(response.json()["models"], model_records, external_supported=True)
