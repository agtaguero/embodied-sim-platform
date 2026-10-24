"""Generation publication cannot inherit an environment-smoke-test status."""
from copy import deepcopy
import pytest

from local_platform.generation import catalog


@pytest.fixture(autouse=True)
def independent_assets(monkeypatch):
    from local_platform.runners import robotwin, maniskill
    monkeypatch.setattr(robotwin, "source_identity", lambda source: {"assets": {"revision": "fixed"}})
    monkeypatch.setattr(robotwin, "asset_reason", lambda *args: "")
    monkeypatch.setattr(maniskill, "missing_assets", lambda *args: [])


def ready_runtime(*args):
    return {"python": "/fixed/python", "python_version": "3.12.0", "versions": {"numpy": "2.2.6"},
            "source_path": "/fixed/source", "available": True, "reason": ""}


def test_installed_expert_is_not_published_without_real_generation_evidence(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    result = catalog.get_catalog()
    assert result["items"] and not any(item["available"] for item in result["items"])
    assert all(item["validation_status"] == "dependencies_checked" for item in result["items"])
    assert all(row["validated_script_tasks"] == 0 for row in result["coverage"])


def test_exact_recipe_runtime_and_code_evidence_required(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    item = catalog.get_catalog()["items"][0]
    evidence = {item["id"]: {"status": "passed", "identity_sha256": item["identity_sha256"], "accepted_episodes": 20}}
    monkeypatch.setattr(catalog, "_evidence", lambda: evidence)
    assert catalog.get_catalog()["items"][0]["available"]
    changed = deepcopy(ready_runtime())
    changed["versions"]["numpy"] = "2.3.0"
    monkeypatch.setattr(catalog, "_runtime", lambda *args: changed)
    assert not catalog.get_catalog()["items"][0]["available"]


def test_missing_runtime_stays_blocked_with_evidence(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    item = catalog.get_catalog()["items"][0]
    monkeypatch.setattr(catalog, "_evidence", lambda: {item["id"]: {"status": "passed", "identity_sha256": item["identity_sha256"], "accepted_episodes": 1}})
    monkeypatch.setattr(catalog, "_runtime", lambda *args: {**ready_runtime(), "available": False, "reason": "missing assets"})
    actual = catalog.get_catalog()["items"][0]
    assert not actual["available"] and actual["reason"] == "missing assets"


def test_robot_and_backend_scope_is_explicit(monkeypatch):
    monkeypatch.setattr(catalog, "_runtime", ready_runtime)
    monkeypatch.setattr(catalog, "_evidence", lambda: {})
    items = catalog.get_catalog()["items"]
    by_task = {item["task_id"]: item for item in items if item["benchmark_id"] == "maniskill"}
    assert by_task["DrawTriangle-v1"]["robot_id"] == "panda_stick"
    assert by_task["StackCube-v1"]["robot_id"] == "panda_wristcam"
    portable = [item for item in items if item["benchmark_id"] == "portable"]
    assert {item["backend_id"] for item in portable} == {"mujoco", "isaacsim"}
    assert {item["method"] for item in portable} == {"SCRIPT_PLANNER", "DEMO_AUGMENT"}
    assert all(item["source_transfer_policy"] == "SAME_BINDING" for item in portable)
    assert all(item["robot_id"] == "panda_7dof_primitive_pusher_v1" for item in portable)
