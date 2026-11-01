"""Model batches retain their requested scope, identity and failure cases."""
import copy
import importlib.metadata
import json
import sys

import pytest
from fastapi.testclient import TestClient

from local_platform import benchmark_rpc, runtimes, server


@pytest.fixture
def client(tmp_path, monkeypatch):
    backend = {"id": "mujoco", "runtime_id": "libero", "available": True,
               "python": sys.executable, "python_version": sys.version.split()[0],
               "versions": {"numpy": importlib.metadata.version("numpy")}}
    catalog = [{"id": "libero", "tasks": [
        {"id": "alpha", "name": "Alpha", "suite": "libero_spatial", "max_episode_steps": 220, "available": True},
        {"id": "beta", "name": "Beta", "suite": "libero_spatial", "max_episode_steps": 220, "available": False, "reason": "still downloading"},
        {"id": "gamma", "name": "Gamma", "suite": "libero_goal", "max_episode_steps": 300, "available": True},
    ], "backends": [backend], "policies": [{"id": "zero"}]}]
    monkeypatch.setattr(runtimes, "get_catalog", lambda config: copy.deepcopy(catalog))
    monkeypatch.setattr(runtimes, "probe_system", lambda config: {})
    monkeypatch.setattr(server, "result_packages", lambda spec: ("numpy",))
    monkeypatch.setattr(benchmark_rpc, "freeze_rpc_overlay", lambda *args: None)
    def start_without_dispatch(self):
        # Plan-only fixtures still own the data root before any startup recovery.
        self.compute_lock.start()
        self._started = True
        try:
            self.store.recover()
        except BaseException:
            self.close()
            raise
    monkeypatch.setattr(server.Manager, "start", start_without_dispatch)
    with TestClient(server.create_app(tmp_path)) as instance:
        instance.app.state.fixture_catalog = catalog
        manager = instance.app.state.manager
        model = {"id": "registered", "algorithm": "pi05-libero", "model_kind": "vision_language_action",
                 "status": "READY", "name": "local pi05", "manifest_sha256": "a" * 64, "weights_sha256": "b" * 64}
        manager.models._save("models", model)
        monkeypatch.setattr(manager.models, "evaluation_binding", lambda identifier, *args, **kwargs:
                            {"model_id": identifier, "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64,
                             "runtime": {"python": sys.executable}, "protocol": {}, "protocol_sha256": "c" * 64})
        yield instance


def request(**changes):
    return {"model_id": "registered", "benchmark_id": "libero", "suite": "libero_spatial",
            "episodes": 2, "capture_mode": "none", **changes}


def create(client, **changes):
    response = client.post("/api/evaluation-plans", json=request(**changes))
    assert response.status_code == 201, response.text
    return response.json()


def test_assets_do_not_block_ready_tasks_and_exclusions_remain_in_denominator(client):
    # Runtime/asset assertions require a deliberate native check; ordinary GET
    # is now explicitly unchecked until that evidence exists.
    status = client.get("/api/models/registered/compatibility?benchmark_id=libero&refresh=true").json()
    assert status["requested_tasks"] == 3 and status["runnable_tasks"] == 2
    missing = next(row for row in status["items"] if row["task_id"] == "beta")
    assert missing["readiness"] == "MISSING_ASSETS" and not missing["runnable"]
    plan = create(client)
    assert plan["status"] == "READY" and plan["runnable_tasks"] == 1 and plan["requested_tasks"] == 2
    assert [row["task_id"] for row in plan["excluded"]] == ["beta"]
    assert "_members" not in plan
    response = client.post(f"/api/evaluation-plans/{plan['id']}/runs")
    assert response.status_code == 202, response.text
    batch = response.json()
    assert batch["planned_tasks"] == 1 and batch["requested_tasks"] == 2
    assert batch["runs"][0]["purpose"] == "model_evaluation"
    assert batch["success_rate"] is None and batch["coverage"] == 0
    assert not any(key.startswith("_") for key in batch["runs"][0])
    store = client.app.state.manager.store
    store.update(batch["run_ids"][0], status="succeeded", result={"episodes": [{"success": False}, {"success": False}]})
    complete = client.get(f"/api/evaluation-batches/{batch['id']}").json()
    assert complete["success_rate"] == 0 and complete["coverage"] == 1
    assert complete["requested_coverage"] == .5 and not complete["full_requested_scope"]
    assert client.app.state.manager.models.model("registered")["status"] == "READY"


def test_plan_and_execution_are_idempotent(client):
    headers = {"Idempotency-Key": "plan-a"}
    first = client.post("/api/evaluation-plans", json=request(), headers=headers)
    assert first.status_code == 201, first.text
    assert client.post("/api/evaluation-plans", json=request(), headers=headers).json()["id"] == first.json()["id"]
    assert client.post("/api/evaluation-plans", json=request(episodes=3), headers=headers).status_code == 409
    route = f"/api/evaluation-plans/{first.json()['id']}/runs"
    batch = client.post(route, headers={"Idempotency-Key": "start-a"}).json()
    assert client.post(route).json()["run_ids"] == batch["run_ids"]
    second = create(client)
    assert client.post(f"/api/evaluation-plans/{second['id']}/runs", headers={"Idempotency-Key": "start-a"}).status_code == 409
    assert len(client.get("/api/runs").json()["items"]) == 1


def test_no_runnable_tasks_is_a_saved_blocked_plan_not_a_fake_score(client):
    plan = create(client, task_ids=["beta"])
    assert plan["status"] == "BLOCKED" and plan["runnable_tasks"] == 0
    assert client.post(f"/api/evaluation-plans/{plan['id']}/runs").status_code == 409
    assert client.get("/api/runs").json()["items"] == []


def test_frozen_plan_tampering_and_runtime_changes_never_create_partial_batch(client):
    plan = create(client)
    client.app.state.manager.inspect()[0][0]["backends"][0]["python_version"] = "changed"
    assert client.post(f"/api/evaluation-plans/{plan['id']}/runs").status_code == 409
    assert not client.get("/api/runs").json()["items"]
    store = client.app.state.manager.store
    with store.lock, store.db:
        row = store.db.execute("SELECT payload FROM evaluation_plans WHERE id=?", (plan["id"],)).fetchone()
        value = json.loads(row[0])
        value["_members"][0]["spec"]["max_steps"] += 1
        store.db.execute("UPDATE evaluation_plans SET payload=? WHERE id=?", (json.dumps(value), plan["id"]))
    assert client.get(f"/api/evaluation-plans/{plan['id']}").status_code == 409


def test_cancel_and_failed_members_do_not_produce_complete_success_rate(client):
    plan = create(client, suite=None)
    batch = client.post(f"/api/evaluation-plans/{plan['id']}/runs").json()
    store = client.app.state.manager.store
    store.update(batch["run_ids"][0], status="failed", error="inference process stopped")
    partial = client.get(f"/api/evaluation-batches/{batch['id']}").json()
    assert partial["success_rate"] is None and partial["failed_tasks"] == 1
    stopped = client.post(f"/api/evaluation-batches/{batch['id']}/cancel").json()
    assert stopped["status"] == "cancelled" and stopped["cancelled_tasks"] == 1
    assert stopped["success_rate"] is None


@pytest.mark.parametrize("fields", [{"task_ids": ["alpha", "alpha"]}, {"task_ids": ["gamma"]},
                                    {"suite": "unknown"}, {"init_state_index": 49, "episodes": 2},
                                    {"seed": 2**31 - 1, "episodes": 2}])
def test_invalid_cases_rejected_before_planning(client, fields):
    assert client.post("/api/evaluation-plans", json=request(**fields)).status_code == 422
    assert not client.get("/api/runs").json()["items"]


def test_unregistered_models_cannot_use_the_new_path(client):
    manager = client.app.state.manager
    model = manager.models.model("registered")
    manager.models._save("models", dict(model, status="REJECTED"))
    response = client.get("/api/models/registered/compatibility?benchmark_id=libero")
    assert response.status_code == 200 and response.json()["runnable_tasks"] == 0
    assert client.post("/api/evaluation-plans", json=request()).status_code == 409


@pytest.mark.parametrize("benchmark", ["libero", "maniskill", "simpler", "robocasa", "robotwin"])
def test_actual_frozen_plan_passes_worker_protocol_validation(client, benchmark):
    manager = client.app.state.manager
    catalog = client.app.state.fixture_catalog[0]
    catalog["id"] = benchmark
    catalog["backends"][0].update(id="mujoco" if benchmark in {"libero", "robocasa"} else "sapien",
                                    capabilities={"cuda_available": False, "render_device_available": True})
    for task in catalog["tasks"]:
        task.update(supported_robots=["panda"], default_robot="panda", supported_observation_modes=["state_dict"])
    plan = create(client, benchmark_id=benchmark, task_ids=["alpha"], suite=None)
    assert plan["runnable_tasks"] == 1, plan
    raw = json.loads(manager.store.db.execute("SELECT payload FROM evaluation_plans WHERE id=?", (plan["id"],)).fetchone()[0])
    member = raw["_members"][0]
    native_spec = dict(member["spec"])
    for key in ("benchmark", "task", "backend", "policy"):
        native_spec[key] = native_spec.pop(key + "_id")
    fixed = member["execution_binding"]["policy"]
    config = {"integration_plan": fixed["integration_plan"], "model_identity": fixed, "binding": {"model_id": "registered"}}
    from local_platform.runners.model_evaluation import _validate_protocol
    _validate_protocol(native_spec, config)
    if benchmark == "maniskill":
        assert native_spec["observation_mode"] == "state_dict"


def test_asset_refresh_and_new_plans_observe_download_completion_without_changing_old_plan(client):
    old = create(client)
    manager = client.app.state.manager
    asset = client.app.state.fixture_catalog[0]["tasks"][1]
    asset.update(available=True, reason="")
    cached = client.get("/api/models/registered/compatibility?benchmark_id=libero").json()
    assert cached["runnable_tasks"] == 2
    fresh = client.get("/api/models/registered/compatibility?benchmark_id=libero&refresh=true").json()
    assert fresh["runnable_tasks"] == 3
    new = create(client)
    assert new["runnable_tasks"] == 2 and not new["excluded"]
    saved = client.get(f"/api/evaluation-plans/{old['id']}").json()
    assert saved["plan_sha256"] == old["plan_sha256"] and saved["runnable_tasks"] == 1
    # Plan creation itself must bypass any remaining stale snapshot.
    manager.cached[1][0]["tasks"][1].update(available=False, reason="old cached result")
    assert create(client)["runnable_tasks"] == 2


@pytest.mark.parametrize("option,capability", [({}, "render_device_available"),
    ({"simulation_backend": "physx_cuda"}, "gpu_physics_available")])
def test_model_runtime_prerequisites_are_consistent_between_compatibility_and_plan(client, option, capability):
    catalog = client.app.state.fixture_catalog[0]
    catalog["id"] = "maniskill"
    catalog["backends"][0].update(id="sapien", capabilities={capability: False})
    for task in catalog["tasks"]:
        task.update(supported_robots=["panda"], default_robot="panda", supported_observation_modes=["state_dict"])
    query = "&simulation_backend=physx_cuda" if option else ""
    status = client.get("/api/models/registered/compatibility?benchmark_id=maniskill&refresh=true" + query).json()
    assert status["runnable_tasks"] == 0
    for item in status["items"]:
        assert item["readiness"] == item["binding"]["readiness"] == "MISSING_RUNTIME"
        assert item["runnable"] is item["binding"]["runnable"] is False
    plan = create(client, benchmark_id="maniskill", suite=None, **option)
    assert plan["status"] == "BLOCKED" and plan["runnable_tasks"] == 0


def test_selected_robotwin_asset_config_updates_nested_binding_and_hash(client):
    from local_platform.model_control import digest
    catalog = client.app.state.fixture_catalog[0]
    catalog["id"] = "robotwin"
    catalog["backends"][0]["id"] = "sapien"
    for task in catalog["tasks"]:
        task["task_config_availability"] = {"randomized": {"available": False, "reason": "background still downloading"}}
    data = client.get("/api/models/registered/compatibility?benchmark_id=robotwin&robotwin_task_config=randomized&refresh=true").json()
    assert data["runnable_tasks"] == 0
    for item in data["items"]:
        plan = item["binding"]
        assert item["readiness"] == plan["readiness"] == "MISSING_ASSETS"
        assert item["runnable"] is plan["runnable"] is False
        assert item["reasons"] == plan["reasons"]
        assert plan["sha256"] == digest({key: value for key, value in plan.items() if key != "sha256"})


def test_stale_ready_model_and_missing_rpc_overlay_are_not_advertised_as_runnable(client, monkeypatch):
    from fastapi import HTTPException
    def stale(*args):
        raise HTTPException(409, "model runtime changed; revalidate")
    monkeypatch.setattr(client.app.state.manager.models, "evaluation_binding", stale)
    data = client.get("/api/models/registered/compatibility?benchmark_id=libero&refresh=true").json()
    assert data["runnable_tasks"] == 0
    assert "revalidate" in data["items"][0]["reasons"][-1]
    catalog = client.app.state.fixture_catalog[0]
    catalog["id"] = "robocasa"
    def missing(*args):
        raise ValueError("RPC overlay missing")
    monkeypatch.setattr(benchmark_rpc, "freeze_rpc_overlay", missing)
    data = client.get("/api/models/registered/compatibility?benchmark_id=robocasa&refresh=true").json()
    assert data["runnable_tasks"] == 0
    assert data["items"][0]["readiness"] == "MISSING_RUNTIME"
    assert "RPC overlay missing" in data["items"][0]["reasons"]
