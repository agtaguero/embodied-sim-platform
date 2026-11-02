"""Discovery metadata fixtures never confer native execution qualification."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform import generation_workbench as workbench
from local_platform.data_assets.registry import OfficialSourceRegistry
from local_platform.generation_display import DurableCatalogDisplay
from local_platform.resources.models import ResourceContent
from local_platform.resources.service import ResourceService, reference, digest


def recipe(identifier, method, *, benchmark="unit", task="task-a", **kwargs):
    return {"id": identifier, "method": method, "benchmark_id": benchmark, "task_id": task,
            "name": identifier, "available": True, "backend_id": "synthetic", **kwargs}


class Display:
    def __init__(self):
        self._lock = threading.Lock()
        self.value = {"items": [], "catalog_status": {"state": "ready", "checked_at": "2026-11-02T00:00:00Z",
            "error": None, "refreshing": False, "cached": False, "stale": False}}

    def _snapshot(self):
        return deepcopy(self.value)

    def read(self, **kwargs):
        raise AssertionError("Discovery must never trigger a catalog read/refresh")


def tasks():
    return [workbench.task_row("unit", "task-a", "Task Alpha"), workbench.task_row("unit", "task-b", "Task Beta")], [
        {"id": "unit", "name": "Synthetic fixture", "total_tasks": 2, "deferred": False}]


@pytest.fixture
def setup(tmp_path):
    resources = ResourceService(tmp_path)
    with resources.repository.transaction():
        resources.repository.db.execute("CREATE TABLE composed_task_instances (version_id TEXT PRIMARY KEY,content_sha256 TEXT NOT NULL,snapshot_sha256 TEXT NOT NULL)")
    display = Display()
    generation = SimpleNamespace(display=display)
    models = SimpleNamespace(items=[], list=lambda: deepcopy(models.items))
    sources = SimpleNamespace(items=[], list=lambda: {"items": deepcopy(sources.items)})
    service = workbench.GenerationWorkbench(generation, resources.repository, models, sources, task_loader=tasks)
    app = FastAPI()
    workbench.mount_generation_workbench_api(app, service)
    with TestClient(app) as client:
        yield service, client, resources, display, models, sources
    resources.close()


def groups(row):
    return {item["id"]: item["operations"] for item in row["routes"]}


def save_task(resources, *, qualified=True, template=None):
    def create(value):
        return resources.create(ResourceContent.model_validate(value))
    asset = create({"kind": "asset", "name": "Fixture cube", "data": {"asset_type": "object", "format": "primitive"}})
    scene = create({"kind": "scene", "name": "Fixture scene", "data": {"objects": [
        {"node_id": "cube", "asset": reference(asset), "position": [0., 0., .05]}]}})
    task = create({"kind": "task", "name": "Fixture fixed push", "data": {"scene": reference(scene),
        "template_id": template or workbench.TEMPLATE_ID, "control_mode": "joint_position",
        "observation_mode": "state_rgb_overview", "success": {"rule": "object_near_goal"}}})
    snapshot = {"synthetic_fixture": True, "state": [1, 2, 3]}
    instance = create({"kind": "instance", "name": "Fixture saved state", "data": {
        "task": reference(task), "seed": 0, "sampling_method": "saved_state",
        "initial_state": {"object_poses": {"cube": {"position": [0., 0., .05]}}},
        "static_configuration": {"template_id": template or workbench.TEMPLATE_ID, "native_snapshot": snapshot}}})
    if qualified:
        with resources.repository.transaction():
            resources.repository.db.execute("INSERT INTO composed_task_instances VALUES (?,?,?)",
                (instance["version_id"], instance["content_sha256"], digest(snapshot)))
    return task, instance


def test_ppo_is_expert_not_real_vla_and_replay_is_not_new_data(setup):
    service, client, _, display, _, _ = setup
    display.value["items"] = [recipe("ppo", "POLICY_ROLLOUT"), recipe("replay", "SOURCE_REPLAY")]
    result = client.get('/api/generation-capabilities').json()
    assert result["read_only"] and not result["execution_authority"]
    row = groups(result["items"][0])
    assert tuple(row) == workbench.ROUTES
    assert row["expert"][0]["implementation_kind"] == "expert_policy"
    assert row["expert"][0]["official_support"] == "unknown"
    assert row["model"][0]["kind"] == "unconfigured"
    replay = next(item for item in row["data"] if item["kind"] == "replay")
    assert replay["entrypoint"] == {"kind": "recipe", "recipe_id": "replay"}
    assert not replay["creates_new_demonstration"]
    imported = next(item for item in row["data"] if item["kind"] == "import")
    assert imported["entrypoint"] == {"kind": "dataset_import"}
    assert not imported["creates_new_demonstration"]


def test_fixed_instance_routes_use_saved_metadata_without_model_loading(setup, monkeypatch):
    service, client, resources, _, models, _ = setup
    task, instance = save_task(resources)
    models.items = [{"id": "vla", "name": "Fixture VLA", "algorithm": "pi05-libero", "status": "READY", "model_kind": "vision_language_action", "weights_path": "/secret/weights"},
                    {"id": "not-ready", "status": "REGISTERED", "model_kind": "vision_language_action"}]
    models.items += [{"id": identifier, "status": "READY", "model_kind": "vision_language_action", **metadata}
                     for identifier, metadata in (("unknown", {"algorithm": "unknown-model"}),
                         ("retired", {"algorithm": "pi0-libero"}), ("null-algorithm", {"algorithm": None}),
                         ("missing-algorithm", {}))]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("No runtime or model process may launch"))
    before = resources.repository.db.total_changes
    result = client.get('/api/generation-capabilities', params={"benchmark_id": "custom"}).json()
    assert resources.repository.db.total_changes == before
    row = result["items"][0]
    assert row["task_ref"] == reference(task) and row["recorded_instance_count"] == 1
    expert, model = groups(row)["expert"][0], groups(row)["model"][0]
    assert expert["status"] == model["status"] == "available"
    assert expert["local_execution"] == "shared_cpu_qualified" and model["local_execution"] == "exclusive"
    assert model["entrypoint"]["instance_ref"] == reference(instance)
    assert model["recorded_ready_models"] == [{"id": "vla", "name": "Fixture VLA",
        "algorithm": "pi05-libero", "execution_profile": None, "io_profile_id": None}]
    assert {item["id"] for item in model["recorded_ready_models"]}.isdisjoint(
        {"unknown", "retired", "null-algorithm", "missing-algorithm"})
    assert "未重新加载" in model["reason"] and "/secret" not in json.dumps(result)


@pytest.mark.parametrize("qualified,template", [(False, None), (True, "unadapted_task")])
def test_plain_or_other_template_metadata_does_not_enable_generation(setup, qualified, template):
    service, _, resources, _, models, _ = setup
    save_task(resources, qualified=qualified, template=template)
    models.items = [{"id": "vla", "status": "READY", "model_kind": "vision_language_action"}]
    row = service.read(benchmark_id="custom")["items"][0]
    for route in ("expert", "model"):
        item = groups(row)[route][0]
        assert item["status"] == "blocked" and "instance_ref" not in item["entrypoint"]


def test_bad_snapshot_credential_is_reported_without_enabling_instance(setup):
    service, _, resources, _, _, _ = setup
    task, instance = save_task(resources)
    resources.repository.db.execute("UPDATE composed_task_instances SET snapshot_sha256='wrong'")
    result = service.read(benchmark_id="custom")
    assert result["resource_metadata"]["invalid_instance_credentials"] == 1
    assert groups(result["items"][0])["expert"][0]["status"] == "blocked"


def test_official_acquisition_needs_fixed_source_evidence_and_is_not_replay(setup):
    service, _, _, display, _, sources = setup
    display.value["items"] = [recipe("input-pool", "DEMO_AUGMENT", source_kind="official")]
    proof = {"kind": "REPOSITORY_REVIEWED_SOURCE", "registry_path": "config/generation/fixed.json",
             "registry_sha256": "a" * 64, "source_record_sha256": "b" * 64}
    sources.items = [{"id": "fixed-source", "benchmark_id": "unit", "task_ids": ["task-a"], "evidence": proof},
                     {"id": "unproven-source", "benchmark_id": "unit", "task_ids": ["task-b"], "source_kind": "official"}]
    result = service.read()
    first = groups(result["items"][0])
    assert first["augmentation"][0]["official_support"] == "unknown"
    acquire = next(item for item in first["data"] if item["kind"] == "official_acquire")
    assert acquire["official_support"] == "documented" and acquire["evidence"][0]["sha256"] == "a" * 64
    assert acquire["entrypoint"] == {"kind": "official_source", "source_id": "fixed-source"}
    assert not acquire["creates_new_demonstration"]
    other = next(item for item in groups(result["items"][1])["data"] if item["kind"] == "official_acquire")
    assert other["status"] == other["official_support"] == "unknown"


@pytest.mark.parametrize("identifier,benchmark,preset", [
    ("portable.panda.mujoco.demo_augment.v1", "portable", "object_xy"),
    ("maniskill.PushCube-v1.augment.v1", "maniskill", "source_object_goal_xy"),
    ("robotwin.stack_blocks_two.clean.augment.v1", "robotwin", "native"),
    ("maniskill.PushCube-v1.mujoco.port.v1", "maniskill", "native_initial_state_support"),
])
def test_legacy_custom_augmentation_and_ports_are_not_official_claims(setup, identifier, benchmark, preset):
    service, _, _, display, _, _ = setup
    method = "SCRIPT_PLANNER" if ".port." in identifier else "DEMO_AUGMENT"
    display.value["items"] = [recipe(identifier, method, benchmark=benchmark, sampling_preset=preset, source_kind="official")]
    row = service.read(benchmark_id=benchmark)["items"][0]
    item = next(item for group in row["routes"] for item in group["operations"] if item["id"] == "recipe:" + identifier)
    assert item["scope"] == "legacy_custom" and item["official_support"] == "unknown"


def test_real_frozen_denominators_include_all_42_deferred_robodojo_tasks(setup):
    service, _, _, _, _, _ = setup
    service.task_loader = workbench.metadata_catalog
    result = service.read(benchmark_id="robodojo", page_size=100)
    benchmark = next(item for item in result["benchmarks"] if item["id"] == "robodojo")
    assert result["total"] == benchmark["total_tasks"] == 42
    assert benchmark["protocol_configurations"] == 54 and benchmark["protocol_cases"] == 6300
    assert all(item["status"] == "user_deferred" and item["entrypoint"] is None
               for row in result["items"] for group in row["routes"] for item in group["operations"])
    assert service.read(benchmark_id="robodojo", route="model")["total"] == 42


@pytest.mark.parametrize("restored", [False, True])
def test_missing_or_restored_scope_does_not_grant_execution(setup, tmp_path, restored):
    service = setup[0]
    service.task_loader = workbench.metadata_catalog
    path = tmp_path / "scope.json"
    if restored:
        path.write_text(json.dumps({"schema_version": "generation-workbench-scope.v1", "decisions": [
            {"benchmark_id": "robodojo", "state": "active", "decided_on": "2026-11-03", "reason": "Synthetic fixture resume"}]}))
    service.scope_loader = lambda: workbench.scope_decisions(path)
    result = service.read(benchmark_id="robodojo", page_size=100)
    assert result["total"] == 42
    assert not next(item for item in result["benchmarks"] if item["id"] == "robodojo")["deferred"]
    assert all(item["status"] == "unknown" and item["entrypoint"] is None
               for row in result["items"] for group in row["routes"] for item in group["operations"])


@pytest.mark.parametrize("status", [
    {"state": "loading", "stale": True, "refreshing": False},
    {"state": "error", "error": "synthetic catalog failure", "stale": True, "cached": True},
    {"state": "ready", "stale": True, "refreshing": True},
])
def test_existing_snapshot_stale_error_and_refresh_state_preserved(setup, status):
    service, _, _, display, _, _ = setup
    display.value["catalog_status"].update(status)
    display.value["items"] = [recipe("old-recipe", "SCRIPT_PLANNER")]
    result = service.read()
    assert result["catalog_status"] == display.value["catalog_status"]
    assert "历史目录快照" in groups(result["items"][0])["expert"][0]["reason"]


def test_peeking_real_display_never_refreshes_or_reads_storage(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Metadata GET may not invoke loader/context/storage")
    display = DurableCatalogDisplay(forbidden, forbidden, tmp_path / "cache")
    monkeypatch.setattr(display._store, "read", forbidden)
    monkeypatch.setattr(display._store, "write", forbidden)
    result = workbench.peek_catalog(SimpleNamespace(display=display))
    assert result["items"] == [] and result["catalog_status"]["state"] == "loading"
    assert not result["catalog_status"]["refreshing"]
    assert not list(tmp_path.rglob("*.json"))
    display.close()


def test_filters_pagination_and_unknown_routes_do_not_change_denominators(setup):
    service, client, _, display, _, _ = setup
    display.value["items"] = [recipe("expert", "SCRIPT_PLANNER")]
    assert client.get('/api/generation-capabilities', params={"q": "ALPHA"}).json()["total"] == 1
    result = client.get('/api/generation-capabilities', params={"page": 2, "page_size": 1}).json()
    assert result["items"][0]["task_id"] == "task-b" and result["total"] == 2
    assert result["benchmarks"][0]["total_tasks"] == 2
    assert service.read(route="expert")["total"] == 1
    assert service.read(task_id="absent")["total"] == 0
    assert service.read(page=100)["items"] == []


@pytest.mark.parametrize("params", [
    {"page": 0}, {"page": -1}, {"page": "bad"}, {"page_size": 101}, {"page_size": 0},
    {"route": "execute"}, {"benchmark_id": "absent"}, {"q": "x" * 241}, {"q": "bad\nfilter"},
])
def test_api_rejects_invalid_filters(setup, params):
    assert setup[1].get('/api/generation-capabilities', params=params).status_code == 422


def test_get_is_read_only_and_does_not_accept_mutating_methods(setup):
    _, client, resources, _, _, _ = setup
    before = list(resources.repository.db.iterdump())
    for _ in range(3):
        assert client.get('/api/generation-capabilities').status_code == 200
    assert client.post('/api/generation-capabilities', json={"execute": True}).status_code == 405
    assert list(resources.repository.db.iterdump()) == before


def test_official_registry_discovery_reads_declarations_only(setup):
    service = setup[0]
    service.task_loader = workbench.metadata_catalog
    service.source_registry = OfficialSourceRegistry()
    result = service.read(page_size=100)
    assert result["metadata_errors"] == []
    assert len(service.source_registry.items) == 148
    assert any(item["kind"] == "official_acquire" for row in result["items"]
               for group in row["routes"] for item in group["operations"])


def test_metadata_errors_do_not_hide_other_routes(setup):
    service, _, _, display, models, _ = setup
    display.value["items"] = [recipe("expert", "SCRIPT_PLANNER")]
    def broken():
        raise ValueError("synthetic model metadata failure")
    models.list = broken
    result = service.read()
    assert result["metadata_errors"] == [{"source": "models", "error": "synthetic model metadata failure"}]
    assert groups(result["items"][0])["expert"][0]["status"] == "available"
