"""Suite transactions, immutable selections and incomplete-result reporting."""
from local_platform.app import factory as app_factory
from local_platform.runs import manager as run_manager
from local_platform.runs import bindings as run_bindings
import copy
import importlib.metadata
import json
import sys
from pathlib import Path

import pytest

from local_platform import runtimes
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def client(tmp_path, monkeypatch):
    tasks = [{"id": "alpha", "name": "A", "suite": "first", "max_episode_steps": 10, "available": True},
             {"id": "beta", "name": "B", "suite": "first", "max_episode_steps": 20, "available": True},
             {"id": "gamma", "name": "C", "suite": "second", "max_episode_steps": 30, "available": True}]
    benchmark = {"id": "libero", "tasks": tasks, "backends": [{"id": "mujoco", "runtime_id": "libero", "available": True,
                 "python": sys.executable, "python_version": sys.version.split()[0],
                 "versions": {"numpy": importlib.metadata.version("numpy")}}], "policies": [{"id": "random"}, {"id": "zero"}]}
    monkeypatch.setattr(runtimes, "get_catalog", lambda config: [copy.deepcopy(benchmark)])
    monkeypatch.setattr(runtimes, "probe_system", lambda config: {})
    # These exercise the control-plane transaction with a synthetic environment;
    # native engine admission and execution have separate tests and evidence.
    monkeypatch.setattr(run_bindings, "result_packages", lambda spec: ("numpy",))
    def start_without_dispatch(self):
        # Keep the real ownership/recovery boundary, but leave synthetic runs queued.
        self.compute_lock.start()
        self._started = True
        try:
            self.store.recover()
        except BaseException:
            self.close()
            raise
    monkeypatch.setattr(run_manager.Manager, "start", start_without_dispatch)
    with authenticated_client(app_factory.create_app(tmp_path)) as instance:
        yield instance


def test_suite_submission_is_frozen_atomic_idempotent_and_uses_task_horizons(client):
    payload = {"benchmark_id": "libero", "suite": "first", "episodes": 2}
    headers = {"Idempotency-Key": "batch-one"}
    response = client.post("/api/batches", json=payload, headers=headers)
    assert response.status_code == 202, response.text
    batch = response.json()
    assert batch["planned_tasks"] == 2 and batch["planned_episodes"] == 4
    assert [run["task_id"] for run in batch["runs"]] == ["alpha", "beta"]
    assert [run["max_steps"] for run in batch["runs"]] == [10, 20]
    assert batch["environment_success_rate"] is None
    assert batch["eligible_for_comparison"] is False
    repeat = client.post("/api/batches", json=payload, headers=headers)
    assert repeat.json()["run_ids"] == batch["run_ids"]
    assert client.post("/api/batches", json=dict(payload, episodes=3), headers=headers).status_code == 409
    assert len(client.get("/api/runs").json()["items"]) == 2


def test_unavailable_member_rejects_whole_batch_without_children(client):
    manager = client.app.state.manager
    tasks = manager.inspect()[0][0]["tasks"]
    tasks[1].update(available=False, reason="asset missing")
    response = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "first"})
    assert response.status_code == 409 and "beta" in response.text
    assert client.get("/api/runs").json()["items"] == []
    assert client.get("/api/batches").json()["items"] == []


@pytest.mark.parametrize("fields", [{"suite": "unknown"}, {"suite": "first", "task_ids": ["gamma"]},
                                   {"task_ids": ["alpha", "alpha"]}, {"task_ids": ["missing"]}])
def test_batch_selection_must_belong_to_suite(client, fields):
    assert client.post("/api/batches", json={"benchmark_id": "libero", **fields}).status_code == 422
    assert not client.get("/api/runs").json()["items"]


def test_partial_execution_never_reports_full_suite_success_rate(client):
    batch = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "first"}).json()
    store = client.app.state.manager.store
    store.update(batch["run_ids"][0], status="succeeded", result={"episodes": [{"success": True}]})
    partial = client.get(f"/api/batches/{batch['id']}").json()
    assert partial["coverage"] == .5 and partial["environment_success_rate"] is None
    store.update(batch["run_ids"][1], status="failed", error="native crash")
    failed = client.get(f"/api/batches/{batch['id']}").json()
    assert failed["status"] == "failed" and failed["failed_tasks"] == 1
    assert failed["environment_success_rate"] is None


def test_complete_environment_results_and_cancelled_children(client):
    batch = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "first"}).json()
    store = client.app.state.manager.store
    store.update(batch["run_ids"][0], status="succeeded", result={"episodes": [{"success": True}, {"success": False}]})
    store.update(batch["run_ids"][1], status="succeeded", result={"episodes": [{"success": False}, {"success": False}]})
    complete = client.get(f"/api/batches/{batch['id']}").json()
    assert complete["coverage"] == 1 and complete["environment_success_rate"] == .25
    assert complete["status"] == "succeeded" and complete["eligible_for_comparison"] is False
    next_batch = client.post("/api/batches", json={"benchmark_id": "libero"}).json()
    cancelled = client.post(f"/api/batches/{next_batch['id']}/cancel").json()
    assert cancelled["status"] == "cancelled" and cancelled["cancelled_tasks"] == 3
    assert all(run["status"] == "cancelled" for run in cancelled["runs"])


def test_removed_test_tasks_and_training_cannot_be_submitted(client):
    for identifier in ("classic-control", "mujoco", "robosuite", "physics-lab", "isaaclab"):
        response = client.post("/api/runs", json={"benchmark_id": identifier, "task_id": "retired", "backend_id": "cpu"})
        assert response.status_code == 410
    assert client.post("/api/training/jobs", json={}).status_code == 405
    assert client.post("/api/models", json={"name": "old baseline", "weights_base64": "AAAA"}).status_code == 405


@pytest.mark.parametrize("options,capability", [
    ({"simulation_backend": "physx_cuda"}, "gpu_physics_available"),
    ({"observation_mode": "rgb"}, "cuda_available"),
    ({"capture_mode": "preview"}, "render_device_available"),
])
def test_native_device_requirements_reject_before_creating_a_run(client, options, capability):
    benchmark = client.app.state.manager.inspect()[0][0]
    benchmark["id"] = "maniskill"
    benchmark["tasks"][0].update(default_observation_mode="state", supported_observation_modes=["state", "rgb"])
    benchmark["backends"][0].update(id="sapien", capabilities={capability: False})
    response = client.post("/api/runs", json={"benchmark_id": "maniskill", "task_id": "alpha",
                                             "backend_id": "sapien", **options})
    assert response.status_code == 409, response.text
    assert client.get("/api/runs").json()["items"] == []


def test_settings_expand_user_paths_without_resolving_venv_interpreter(client, tmp_path):
    executable = tmp_path / "python"
    executable.symlink_to(sys.executable)
    response = client.put("/api/settings", json={"runtimes": {"libero": {
        "python": str(executable), "source_path": "~"}}})
    assert response.status_code == 200, response.text
    saved = response.json()["runtimes"]["libero"]
    assert saved["python"] == str(executable)
    assert saved["source_path"] == str(Path.home())


def test_preset_for_one_native_task_cannot_be_applied_to_a_mixed_batch(client):
    benchmark = client.app.state.manager.inspect()[0][0]
    benchmark["id"] = "simpler"
    benchmark["backends"][0]["id"] = "sapien"
    benchmark["tasks"][0]["protocol_presets"] = [{"id": "official-camera-a"}]
    wrong = client.post("/api/batches", json={"benchmark_id": "simpler", "suite": "first",
                                              "simpler_preset": "official-camera-a"})
    assert wrong.status_code == 422
    assert client.get("/api/runs").json()["items"] == []
    correct = client.post("/api/batches", json={"benchmark_id": "simpler", "task_ids": ["alpha"],
                                                "simpler_preset": "official-camera-a"})
    assert correct.status_code == 202, correct.text
    assert correct.json()["runs"][0]["simpler_preset"] == "official-camera-a"


def test_native_texture_observation_alias_is_not_rejected_as_unknown(client):
    benchmark = client.app.state.manager.inspect()[0][0]
    benchmark["id"] = "maniskill"
    benchmark["backends"][0].update(id="sapien", capabilities={"cuda_available": False})
    benchmark["tasks"][0]["supported_observation_modes"] = ["state", "any_textures"]
    payload = {"benchmark_id": "maniskill", "task_id": "alpha", "backend_id": "sapien"}
    assert client.post("/api/runs", json={**payload, "observation_mode": "rgbd"}).status_code == 409
    assert client.post("/api/runs", json={**payload, "observation_mode": "any_textures"}).status_code == 422


def test_overview_counts_entire_large_batch_beyond_recent_history_limit(client):
    manager = client.app.state.manager
    benchmark = manager.inspect()[0][0]
    benchmark["tasks"] = [dict(id=f"native-{index}", name=f"Task {index}", suite="large",
                               max_episode_steps=10, available=True) for index in range(365)]
    response = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "large"})
    assert response.status_code == 202, response.text
    batch = response.json()
    overview = client.get("/api/overview").json()
    assert batch["planned_tasks"] == 365
    assert len(overview["runs"]) == 5
    assert overview["summary"]["total_runs"] == overview["summary"]["active_runs"] == 365
    assert overview["summary"]["completed_runs"] == 0
    outside_recent = [identifier for identifier in batch["run_ids"]
                      if identifier not in {run["id"] for run in overview["runs"]}]
    manager.store.update(outside_recent[0], status="succeeded")
    manager.store.update(outside_recent[1], status="failed")
    manager.store.update(outside_recent[2], status="cancelled")
    manager.store.update(outside_recent[3], status="running")
    updated = client.get("/api/overview").json()
    assert updated["summary"]["total_runs"] == 365
    assert updated["summary"]["completed_runs"] == 1
    assert updated["summary"]["active_runs"] == 362


def test_batch_reads_project_large_results_and_never_expose_private_fields(client, monkeypatch):
    batch = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "first"}).json()
    store = client.app.state.manager.store
    large = "trajectory-and-provenance-must-stay-in-sqlite:" + "x" * (2 * 1024**2)
    store.update(batch["run_ids"][0], status="succeeded", result={
        "episodes": [{"success": True}], "trajectory": [{"step": 1, "values": [0] * 8}],
        "provenance": {"large_native_evidence": large}},
        _runtime_config={"private": large}, _command_prefix=["private-python"],
        _expected_versions={"private-package": "1"}, _policy_epoch="private-epoch",
        _future_private_field="must-also-be-filtered", execution_binding={"private": large})
    store.update(batch["run_ids"][1], status="succeeded", result={"episodes": [{"success": False}],
                                                                "trajectory": [{"large": large}]})

    def reject_full_run_read(*args, **kwargs):
        raise AssertionError("Batch snapshots must not load complete run payloads through Store.get")

    original_loads = json.loads
    parsed_sizes = []

    def bounded_loads(value, *args, **kwargs):
        parsed_sizes.append(len(value))
        assert len(value) < 64 * 1024, "Large results/private bindings reached Python JSON decoding"
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(store, "get", reject_full_run_read)
    monkeypatch.setattr(json, "loads", bounded_loads)
    detail = client.get(f"/api/batches/{batch['id']}")
    listing = client.get("/api/batches")
    assert detail.status_code == listing.status_code == 200
    values = [detail.json(), listing.json()["items"][0]]
    assert values[0] == values[1]
    for value in values:
        assert value["environment_success_rate"] == .5 and value["coverage"] == 1
        assert value["completed_tasks"] == value["finished_tasks"] == 2
        assert [run["id"] for run in value["runs"]] == batch["run_ids"]
        assert all(not key.startswith("_") and key not in {"result", "execution_binding"}
                   for run in value["runs"] for key in run)
    assert parsed_sizes


def test_batch_runs_store_the_same_record_shape_as_single_runs(client):
    store = client.app.state.manager.store
    batch = client.post("/api/batches", json={"benchmark_id": "libero", "suite": "first", "episodes": 1}).json()
    single = client.post("/api/runs", json={"benchmark_id": "libero", "task_id": "alpha", "backend_id": "mujoco",
                                           "policy_id": "random", "episodes": 1, "max_steps": 10})
    assert single.status_code in (200, 201, 202), single.text
    member = store.get(batch["run_ids"][0], private=True)
    alone = store.get(single.json()["id"], private=True)
    assert set(member) - set(alone) == {"batch_id"}
    assert set(alone) <= set(member)
    assert member["submission_origin"] == "batch" and alone["submission_origin"] == "run"
    assert member["created_at"] == batch["created_at"] and member["status"] == "queued"


def test_scoped_batch_uses_static_selection_and_checks_every_member_before_writing(client, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from local_platform.benchmarks import catalog

    manager = client.app.state.manager
    monkeypatch.setattr(manager, "cluster_execution", SimpleNamespace(environment_routes={"libero": "generic_run.libero"}))
    monkeypatch.setattr(manager, "inspect", lambda: pytest.fail("suite selection ran a cross-image probe"))
    monkeypatch.setattr(catalog, "manifest", lambda key: {"tasks": [
        {"id": "alpha", "suite": "first", "max_episode_steps": 10},
        {"id": "beta", "suite": "first", "max_episode_steps": 20},
        {"id": "gamma", "suite": "second", "max_episode_steps": 30},
    ]})
    checked = []

    def preflight(spec):
        checked.append((spec.task_id, spec.backend_id, spec.max_steps))
        if spec.task_id == "beta":
            raise HTTPException(409, "beta asset missing")
        return {"cluster": {"image_digest": "test"}, "python": "/app/.venv/bin/python", "versions": {}}

    monkeypatch.setattr(manager, "_prepare_cluster", preflight)
    payload = {"benchmark_id": "libero", "suite": "first"}
    assert client.post("/api/batches", json={**payload, "task_ids": ["gamma"]}).status_code == 422
    assert not checked
    response = client.post("/api/batches", json=payload)
    assert response.status_code == 409 and "beta" in response.text
    assert checked == [("alpha", "mujoco", 10), ("beta", "mujoco", 20)]
    assert client.get("/api/runs").json()["items"] == []
    assert client.get("/api/batches").json()["items"] == []
    accepted = client.post("/api/batches", json={**payload, "task_ids": ["alpha"]})
    assert accepted.status_code == 202, accepted.text
    assert len(accepted.json()["run_ids"]) == 1
