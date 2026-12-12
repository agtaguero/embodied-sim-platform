"""API and persistence invariants with a fake worker; no native execution proof."""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.asset_inspection.service import AssetInspectionService, STAGING_OWNER, encoded
from local_platform.composed_tasks.api import mount_composed_tasks_api
from local_platform.composed_tasks.service import ComposedTaskService
from local_platform.execution_capacity import ExecutionCapacity
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.service import ResourceFileService
from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import content, digest, reference
from local_platform.scene_composition.service import SceneCompositionService


def fake_result(request, scratch):
    """Return explicit fabricated state evidence for lifecycle tests only."""
    identity = {"sources": {"fake_worker": "0" * 64}, "versions": {"fake_worker": "1"}}
    identity["sha256"] = digest(identity)
    observation = {"joint_positions": [0.] * 7, "object_position_m": [.45, 0., .03],
                   "goal_position_m": [.6, 0., .03], "simulation_seconds": 1.}
    snapshot = {"schema_version": "composed-task-state.v1", "spec": "mjSTATE_INTEGRATION",
                "state_count": 4, "values": [1., .45, 0., .03], "seed": request["composition"]["seed"],
                "model_identity_sha256": "2" * 64, "runtime_identity_sha256": identity["sha256"],
                "task_identity_sha256": digest(request["task"]), "baseline_observation": observation}
    snapshot["sha256"] = digest(snapshot)
    result = {"schema_version": "composed-task-execution.v1", "operation": request["operation"],
              "snapshot": snapshot, "initial_state": {
                  "object_poses": {"object": {"position": [.45, 0., .03]}},
                  "joint_positions": {"robot": [0.] * 7}},
              "observation": observation, "runtime_identity": identity,
              "model_identity_sha256": "2" * 64,
              "composition": {"seed_text": str(request["composition"]["seed"]),
                              "model_identity_sha256": "2" * 64},
              "task_contract": deepcopy(request["task"]["data"])}
    if request["operation"] == "trial":
        result.update(success=False, termination="time_limit", execution_status="completed",
                      control_steps=request["max_steps"], trajectory=[],
                      initial_observation=observation, final_observation=observation)
    return result


@contextmanager
def application(directory):
    resources = ResourceService(directory)
    files = ResourceFileService(resources, directory)
    capacity = ExecutionCapacity(directory / 'execution-owner').start()
    tasks = ComposedTaskService(files, directory, runner=fake_result, capacity=capacity)
    app = FastAPI()
    mount_resource_api(app, resources)
    mount_resource_files_api(app, files)
    mount_composed_tasks_api(app, tasks)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, resources, files, tasks
    finally:
        tasks.close()
        tasks.capacity.close()
        resources.close()


@pytest.fixture
def api(tmp_path):
    with application(tmp_path) as value:
        yield value


def resource(client, kind, name, data):
    response = client.post("/api/resources", json={"kind": kind, "name": name, "data": data})
    assert response.status_code == 201, response.text
    return response.json()


def make_scene(client, *, native_robot=False, randomized=False):
    if native_robot:
        raw = b'<mujoco><worldbody><body name="hand"><geom type="sphere" size=".1"/></body></worldbody></mujoco>'
        robot = resource(client, "asset", "Fake worker robot", {
            "asset_type": "robot", "format": "mjcf", "entrypoint": "robot.xml",
            "files": [{"path": "robot.xml", "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}]})
        uploaded = client.put(f"/api/resource-files/{robot['resource_id']}/versions/{robot['version_id']}/content",
                              params={"path": "robot.xml"}, content=raw)
        assert uploaded.status_code == 200, uploaded.text
    else:
        robot = resource(client, "asset", "Fake worker robot", {
            "asset_type": "robot", "format": "primitive", "declared_properties": {"shape": "box"}})
    assets = [robot]
    for name, kind, properties in (
            ("object", "object", {"shape": "box", "half_size_m": [.03] * 3}),
            ("goal", "object", {"shape": "goal_marker", "radius_m": .04}),
            ("floor", "environment", {"shape": "plane"})):
        assets.append(resource(client, "asset", name, {
            "asset_type": kind, "format": "primitive", "declared_properties": properties}))
    data = {"objects": [{"node_id": name, "asset": reference(asset), "position": position}
                        for name, asset, position in zip(
                            ["robot", "object", "goal", "floor"], assets,
                            [[0., 0., 0.], [.45, 0., .03], [.6, 0., .03], [0., 0., 0.]])],
            "physics": {"engine": "mujoco", "gravity_m_s2": [0., 0., -9.81], "timestep_seconds": .002}}
    if randomized:
        data["randomization"] = [{"node_id": "object", "parameter": "position.x",
                                  "minimum": .44, "maximum": .46}]
    return resource(client, "scene", "Fake worker scene", data), assets


def make_task(client, scene=None, **overrides):
    if scene is None:
        scene, _ = make_scene(client)
    response = client.post("/api/composed-tasks/tasks", json={"name": "Push configuration",
        "scene": reference(scene), "robot_node_id": "robot", "object_node_id": "object",
        "goal_node_id": "goal", **overrides})
    assert response.status_code == 201, response.text
    return response.json()


def sample(client, task, seed=0):
    response = client.post("/api/composed-tasks/sample", json={
        "task": reference(task), "name": "Saved initial state", "seed": seed})
    assert response.status_code == 201, response.text
    return response.json()


def trial(client, instance, **settings):
    response = client.post("/api/composed-tasks/trials", json={"instance": reference(instance), **settings})
    assert response.status_code == 201, response.text
    return response.json()


def new_version(client, record, **changes):
    value = content(record)
    value.update(changes)
    response = client.post(f"/api/resources/{record['resource_id']}/versions", json={
        "expected_version_id": record["version_id"], "content": value})
    assert response.status_code == 201, response.text
    return response.json()


def test_capabilities_validation_and_exact_seed_snapshot_persistence(api, tmp_path):
    client, resources, files, service = api
    capabilities = client.get("/api/composed-tasks/capabilities").json()
    assert capabilities["purpose"] == "configuration_trial"
    assert capabilities["native_saved_state"] and not capabilities["automatic_retry"]
    assert capabilities["limits"]["max_steps"] == 600
    task = make_task(client)
    service.runner = lambda *_: pytest.fail("configuration validation must not execute")
    checked = client.post("/api/composed-tasks/validate", json={"ref": reference(task)}).json()
    assert checked["status"] == "configuration_supported" and not checked["native_checked"]
    service.runner = fake_result
    seed = 2**63 - 1
    saved = sample(client, task, seed)
    instance = saved["instance"]
    assert instance["data"]["seed"] == seed
    assert instance["data"]["sampled_parameters"]["seed_text"] == str(seed)
    assert saved["native_validation"]["seed_text"] == str(seed)
    snapshot = instance["data"]["static_configuration"]["native_snapshot"]
    assert saved["native_validation"]["snapshot_sha256"] == digest(snapshot)
    assert instance["data"]["task"] == reference(task)
    assert instance["metadata_only"] and not instance["executable"]
    assert saved["native_validation"]["staging_cleanup"]["status"] == "completed"
    assert not list(service.directory.glob("request-*"))
    assert client.get("/api/composed-tasks/trials").json()["total"] == 0
    restarted = ComposedTaskService(files, tmp_path, runner=fake_result, capacity=service.capacity)
    assert restarted._instance(reference(instance))[0] == instance
    assert resources.incoming(task["resource_id"])["external_items"] == []


def test_trial_replays_fixed_versions_after_latest_scene_and_task_change(api):
    client, resources, _, service = api
    scene, _ = make_scene(client)
    task = make_task(client, scene, max_steps=10)
    first, second = sample(client, task, 9007199254740993), sample(client, task, 9007199254740993)
    instance = first["instance"]
    assert instance["data"] == second["instance"]["data"]
    new_version(client, scene, name="New scene version")
    data = deepcopy(task["data"]); data["max_steps"] = 1
    new_version(client, task, data=data)
    seen = []
    def run(request, scratch):
        seen.append(deepcopy(request))
        assert request["snapshot"] == instance["data"]["static_configuration"]["native_snapshot"]
        return fake_result(request, scratch)
    service.runner = run
    report = trial(client, instance, max_steps=7)
    assert report["status"] == "completed" and report["result"]["success"] is False
    assert report["result"]["termination"] == "time_limit"
    assert report["task"] == reference(task) and report["scene"] == reference(scene)
    assert seen[0]["task"] == task and seen[0]["max_steps"] == 7
    assert seen[0]["composition"]["seed"] == 9007199254740993
    assert resources.get(instance["resource_id"], instance["version_id"]) == instance
    assert client.post("/api/composed-tasks/trials", json={
        "instance": reference(instance), "max_steps": 11}).status_code == 422
    assert len(seen) == 1


@pytest.mark.parametrize("route,field,kind", [
    ("/tasks", "scene", "scene"), ("/validate", "ref", "task"),
    ("/sample", "task", "task"), ("/trials", "instance", "instance")])
def test_forged_reference_never_reaches_worker(api, route, field, kind):
    client, _, _, service = api
    scene, _ = make_scene(client); task = make_task(client, scene)
    instance = sample(client, task)["instance"]
    ref = reference({"scene": scene, "task": task, "instance": instance}[kind])
    ref["content_sha256"] = "f" * 64
    payload = {field: ref}
    if route == "/tasks":
        payload.update(name="Task", robot_node_id="robot", object_node_id="object", goal_node_id="goal")
    if route == "/sample": payload["name"] = "Instance"
    service.runner = lambda *_: pytest.fail("forged reference must not execute")
    assert client.post("/api/composed-tasks" + route, json=payload).status_code == 409


@pytest.mark.parametrize("method", ["copy", "new_version", "metadata_create"])
def test_metadata_writes_do_not_inherit_local_sample_qualification(api, method):
    client, _, _, service = api
    original = sample(client, make_task(client))["instance"]
    if method == "copy":
        response = client.post(f"/api/resources/{original['resource_id']}/copies", json={"name": "Copy"})
        assert response.status_code == 201, response.text
        altered = response.json()
    elif method == "new_version":
        altered = new_version(client, original, name="Edited instance")
    else:
        altered = resource(client, "instance", "Manual instance", original["data"])
    service.runner = lambda *_: pytest.fail("metadata does not grant execution qualification")
    rejected = client.post("/api/composed-tasks/trials", json={"instance": reference(altered)})
    assert rejected.status_code == 409 and "采样" in rejected.text


def test_export_import_preserves_state_but_not_local_qualification(api, tmp_path):
    client, _, _, _ = api
    original = sample(client, make_task(client))["instance"]
    bundle = client.get(f"/api/resources/{original['resource_id']}/export").json()
    with application(tmp_path / "imported") as (target, _, _, service):
        imported = target.post("/api/resources/import", json=bundle)
        assert imported.status_code == 201, imported.text
        assert target.get(f"/api/resources/{original['resource_id']}").json()["data"] == original["data"]
        service.runner = lambda *_: pytest.fail("import cannot grant local qualification")
        assert target.post("/api/composed-tasks/trials", json={"instance": reference(original)}).status_code == 409


def test_qualification_snapshot_digest_is_checked_before_worker(api):
    client, resources, _, service = api
    instance = sample(client, make_task(client))["instance"]
    with resources.repository.transaction():
        resources.repository.db.execute("UPDATE composed_task_instances SET snapshot_sha256=? WHERE version_id=?",
                                        ("0" * 64, instance["version_id"]))
    service.runner = lambda *_: pytest.fail("snapshot qualification mismatch must not execute")
    assert client.post("/api/composed-tasks/trials", json={"instance": reference(instance)}).status_code == 409


@pytest.mark.parametrize("worker_fails", [False, True])
def test_running_and_finished_trials_pin_inputs_until_explicit_deletion(api, worker_fails):
    client, resources, _, service = api
    scene, assets = make_scene(client); task = make_task(client, scene)
    instance = sample(client, task)["instance"]
    def run(request, scratch):
        for record in [instance, task, scene, *assets]:
            assert client.delete("/api/resources/" + record["resource_id"]).status_code == 409
        pins = resources.incoming(instance["resource_id"])["external_items"]
        assert {pin["owner_kind"] for pin in pins} == {"asset_inspection", "composed_task_trial"}
        assert client.delete("/api/composed-tasks/trials/" + pins[0]["owner_id"]).status_code == 409
        if worker_fails: raise RuntimeError("fake trial failure")
        return fake_result(request, scratch)
    service.runner = run
    report = trial(client, instance)
    assert report["status"] == ("failed" if worker_fails else "completed")
    assert report["staging_cleanup"]["status"] == "completed"
    pins = resources.incoming(instance["resource_id"])["external_items"]
    assert [pin["owner_kind"] for pin in pins] == ["composed_task_trial"]
    assert client.get("/api/composed-tasks/trials").json()["total"] == 1
    page = client.get("/api/composed-tasks/trials", params={"page": 2**62}).json()
    assert page == {"items": [], "total": 1, "page": 2**62, "page_size": 20}
    assert client.get("/api/composed-tasks/trials/" + report["id"]).json() == report
    assert client.delete("/api/resources/" + instance["resource_id"]).status_code == 409
    assert client.delete("/api/composed-tasks/trials/" + report["id"]).status_code == 200
    assert client.get("/api/composed-tasks/trials/" + report["id"]).status_code == 404
    for record in [instance, task, scene, *assets]:
        assert client.delete("/api/resources/" + record["resource_id"]).status_code == 200


def test_missing_file_prevents_worker_and_preserves_failure_report(api):
    client, resources, files, service = api
    scene, assets = make_scene(client, native_robot=True); task = make_task(client, scene)
    (files.root / assets[0]["data"]["files"][0]["sha256"]).unlink()
    service.runner = lambda *_: pytest.fail("missing files must never reach the worker")
    response = client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Missing"})
    assert response.status_code == 422, response.text
    report = client.get("/api/composed-tasks/trials/" + response.json()["detail"]["report_id"]).json()
    assert report["status"] == "failed" and report["static_check"]["status"] == "failed"
    assert "staging" not in report and report["result"] is None
    assert resources.list(kind="instance")["total"] == 0
    assert resources.incoming(task["resource_id"])["external_items"] == []


def test_worker_failure_cleans_staged_inputs_with_retained_blob_inventory(api):
    client, resources, files, service = api
    scene, assets = make_scene(client, native_robot=True); task = make_task(client, scene)
    declaration = assets[0]["data"]["files"][0]
    def fail(request, scratch):
        path = Path(request["composition"]["nodes"][0]["entrypoint"])
        assert path.read_bytes() == (files.root / declaration["sha256"]).read_bytes()
        assert path.stat().st_mode & 0o222 == 0
        (scratch / "stderr.log").write_text("fake diagnostic")
        raise HTTPException(503, "fake worker unavailable")
    service.runner = fail
    response = client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Failed"})
    assert response.status_code == 422
    report = service.get_trial(response.json()["detail"]["report_id"])
    assert report["error"] == "fake worker unavailable" and report["staging_cleanup"]["status"] == "completed"
    assert not list(service.directory.glob("request-*"))
    inventory = json.loads(resources.repository.db.execute(
        "SELECT document FROM asset_inspection_cleanup WHERE report_id=?", (report["id"],)).fetchone()[0])
    staged = next(item for item in inventory["files"] if item["path"].endswith("/robot.xml"))
    assert staged["sha256"] == staged["retained_blob_sha256"] == declaration["sha256"]
    assert (files.root / declaration["sha256"]).is_file()
    assert resources.incoming(task["resource_id"])["external_items"] == []


def test_sample_report_cannot_be_deleted_between_instance_commit_and_cleanup(api, monkeypatch):
    client, resources, _, service = api
    task = make_task(client)
    cleanup = service._cleanup_staging
    observed = []

    def check_before_cleanup(report):
        persisted = service.get_trial(report["id"])
        assert persisted["status"] == "running"
        assert persisted["result"] == report["result"]
        assert persisted["instance"] == report["instance"]
        assert "staging_cleanup" not in persisted
        instance = service._instance(persisted["instance"])[0]
        assert instance["data"]["static_configuration"]["native_snapshot"] == persisted["result"]["snapshot"]
        pins = resources.incoming(task["resource_id"])["external_items"]
        assert any(pin["owner_kind"] == "asset_inspection" and pin["owner_id"] == report["id"] for pin in pins)
        assert client.delete("/api/composed-tasks/trials/" + report["id"]).status_code == 409
        observed.append(persisted)
        return cleanup(report)

    monkeypatch.setattr(service, "_cleanup_staging", check_before_cleanup)
    saved = sample(client, task)
    assert len(observed) == 1
    report = service.get_trial(saved["report_id"])
    assert report["status"] == "completed" and report["staging_cleanup"]["status"] == "completed"
    assert resources.incoming(task["resource_id"])["external_items"] == []
    assert client.delete("/api/composed-tasks/trials/" + report["id"]).status_code == 200
    assert service._instance(reference(saved["instance"]))[0] == saved["instance"]


def test_process_exit_after_sample_commit_recovers_staging_and_preserves_qualification(api, tmp_path):
    client, resources, files, service = api
    scene, assets = make_scene(client, native_robot=True)
    task = make_task(client, scene)
    project = Path(__file__).resolve().parents[2]
    child_code = """
import os
from pathlib import Path
import sys
from tests.resources.test_composed_tasks_api import fake_result
from local_platform.resources.service import ResourceService
from local_platform.resources.service import reference
from local_platform.resource_files.service import ResourceFileService
from local_platform.composed_tasks.service import ComposedTaskService
from local_platform.execution_capacity import ExecutionCapacity

directory = Path(sys.argv[1])
resources = ResourceService(directory)
files = ResourceFileService(resources, directory)
capacity = ExecutionCapacity(directory / 'execution-owner').start()
service = ComposedTaskService(files, directory, runner=fake_result, capacity=capacity)
def terminate_before_cleanup(report):
    os._exit(73)
service._cleanup_staging = terminate_before_cleanup
task = resources.get(sys.argv[2], sys.argv[3])
service.sample(task=reference(task), seed=9007199254740993, name='Committed before process exit')
raise AssertionError('Sample unexpectedly returned past process exit hook')
"""
    service.capacity.close()  # Transfer this isolated test control plane to the crash process.
    child = subprocess.run([sys.executable, "-c", child_code, str(tmp_path),
                            task["resource_id"], task["version_id"]],
                           cwd=project, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                           "PYTHONPATH": str(project)},
                           capture_output=True, text=True, timeout=20)
    service.capacity = ExecutionCapacity(tmp_path / 'execution-owner').start()
    assert child.returncode == 73, child.stderr
    rows = resources.repository.db.execute("SELECT document FROM asset_inspections").fetchall()
    assert len(rows) == 1
    pending = json.loads(rows[0][0])
    assert pending["status"] == "running" and pending["operation"] == "sample"
    assert "staging_cleanup" not in pending and pending["result"]["snapshot"]
    instance = service._instance(pending["instance"])[0]
    assert instance["data"]["seed"] == 9007199254740993
    scratch = service.directory / pending["staging"]["name"]
    assert scratch.is_dir() and (scratch / STAGING_OWNER).is_file()
    assert [pin["owner_kind"] for pin in resources.incoming(task["resource_id"])["external_items"]] == ["asset_inspection"]
    assert client.delete("/api/composed-tasks/trials/" + pending["id"]).status_code == 409

    restarted = ComposedTaskService(files, tmp_path, runner=fake_result, capacity=service.capacity)
    recovered = restarted.get_trial(pending["id"])
    assert recovered["status"] == "interrupted" and recovered["staging_cleanup"]["status"] == "completed"
    assert recovered["instance"] == reference(instance) and recovered["result"] == pending["result"]
    assert not scratch.exists() and resources.incoming(task["resource_id"])["external_items"] == []
    assert restarted._instance(reference(instance))[0] == instance
    assert resources.repository.db.execute("SELECT COUNT(*) FROM composed_task_instances").fetchone()[0] == 1
    inventory = json.loads(resources.repository.db.execute(
        "SELECT document FROM asset_inspection_cleanup WHERE report_id=?", (pending["id"],)).fetchone()[0])
    staged = next(item for item in inventory["files"] if item["path"].endswith("/robot.xml"))
    assert staged["sha256"] == staged["retained_blob_sha256"] == assets[0]["data"]["files"][0]["sha256"]
    assert restarted.trial(instance=reference(instance), max_steps=1)["status"] == "completed"
    assert client.delete("/api/composed-tasks/trials/" + pending["id"]).status_code == 200
    assert restarted._instance(reference(instance))[0] == instance


@pytest.mark.parametrize("mutation", ["schema", "operation", "error", "missing_snapshot", "empty_snapshot",
                                     "empty_state", "missing_identity", "null_identity", "identity_hash",
                                     "snapshot_hash", "task_identity", "model_identity", "state_count", "seed",
                                     "boolean_state", "oversize"])
def test_invalid_sample_results_never_create_qualified_instance(api, mutation):
    client, resources, _, service = api
    task = make_task(client)
    def malformed(request, scratch):
        result = fake_result(request, scratch)
        if mutation == "schema": result["schema_version"] = "other.v1"
        elif mutation == "operation": result["operation"] = "trial"
        elif mutation == "error": result["error"] = "native failure"
        elif mutation == "missing_snapshot": del result["snapshot"]
        elif mutation == "empty_snapshot": result["snapshot"] = {}
        elif mutation == "empty_state": result["initial_state"] = {}
        elif mutation == "missing_identity": del result["runtime_identity"]
        elif mutation == "null_identity": result["runtime_identity"] = None
        elif mutation == "identity_hash": result["runtime_identity"]["sha256"] = "0" * 64
        elif mutation == "snapshot_hash": result["snapshot"]["sha256"] = "0" * 64
        elif mutation in {"task_identity", "model_identity", "state_count", "boolean_state", "seed"}:
            snapshot = result["snapshot"]
            if mutation == "task_identity": snapshot["task_identity_sha256"] = "0" * 64
            elif mutation == "model_identity": snapshot["model_identity_sha256"] = "0" * 64
            elif mutation == "state_count": snapshot["state_count"] += 1
            elif mutation == "boolean_state": snapshot["values"][0] = True
            elif mutation == "seed": snapshot["seed"] += 1
            snapshot["sha256"] = digest({key: value for key, value in snapshot.items() if key != "sha256"})
        elif mutation == "oversize": result["padding"] = "x" * (2 * 1024**2)
        return result
    service.runner = malformed
    response = client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Invalid result"})
    assert response.status_code == 422, response.text
    report = service.get_trial(response.json()["detail"]["report_id"])
    assert report["status"] == "failed" and report["staging_cleanup"]["status"] == "completed"
    assert resources.list(kind="instance")["total"] == 0
    assert resources.repository.db.execute("SELECT COUNT(*) FROM composed_task_instances").fetchone()[0] == 0
    assert not list(service.directory.glob("request-*"))


@pytest.mark.parametrize("changes", [{"success": None}, {"success": 1}, {"termination": None}])
def test_trial_requires_independent_success_and_termination_evidence(api, changes):
    client, _, _, service = api
    instance = sample(client, make_task(client))["instance"]
    service.runner = lambda request, scratch: {**fake_result(request, scratch), **changes}
    report = trial(client, instance)
    assert report["status"] == "failed" and report["result"] is None
    assert report["staging_cleanup"]["status"] == "completed"


@pytest.mark.parametrize("path,changes", [
    ("tasks", {"name": "   "}), ("tasks", {"max_steps": True}), ("tasks", {"max_steps": 601}),
    ("tasks", {"goal_node_id": "object"}), ("tasks", {"initialization_parameters": {}}),
    ("tasks", {"success_parameters": {"tolerance_m": 100.}}), ("tasks", {"extra": 1}),
    ("sample", {"name": "   "}), ("sample", {"seed": True}), ("sample", {"seed": "1"}),
    ("sample", {"seed": -1}), ("sample", {"seed": 2**63}), ("sample", {"extra": 1}),
    ("trials", {"max_steps": True}), ("trials", {"max_steps": 0}), ("trials", {"max_steps": 601}),
    ("trials", {"render": "true"}), ("trials", {"extra": 1}), ("validate", {"extra": 1})])
def test_strict_requests_reject_before_worker(api, path, changes):
    client, _, _, service = api
    scene, _ = make_scene(client); task = make_task(client, scene)
    instance = sample(client, task)["instance"]
    bodies = {"tasks": {"name": "Task", "scene": reference(scene), "robot_node_id": "robot",
                         "object_node_id": "object", "goal_node_id": "goal"},
              "sample": {"name": "Instance", "task": reference(task)},
              "trials": {"instance": reference(instance)}, "validate": {"ref": reference(task)}}
    service.runner = lambda *_: pytest.fail("invalid request must not execute")
    response = client.post("/api/composed-tasks/" + path, json={**bodies[path], **changes})
    assert response.status_code == 422, response.text


def test_stale_checker_and_busy_gate_do_not_execute(api, monkeypatch):
    client, resources, _, service = api
    task = make_task(client)
    service.runner = lambda *_: pytest.fail("stale or busy runtime must not execute")
    with (service.directory / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        response = client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Busy"})
        assert response.status_code == 409
    assert resources.repository.db.execute("SELECT COUNT(*) FROM asset_inspections").fetchone()[0] == 0
    monkeypatch.setattr(service, "_checker_identity", lambda: "changed")
    response = client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Stale"})
    assert response.status_code == 422
    report = service.get_trial(response.json()["detail"]["report_id"])
    assert report["status"] == "failed" and "重启" in report["error"] and "staging" not in report


def test_recovery_only_owns_composed_reports_and_keeps_trial_pin(api, tmp_path):
    client, resources, files, service = api
    scene, assets = make_scene(client); task = make_task(client, scene)
    instance = sample(client, task)["instance"]
    other_services = [AssetInspectionService(files, tmp_path, capacity=service.capacity), SceneCompositionService(files, tmp_path, capacity=service.capacity)]
    pending = []
    for kind, record, id in [("asset", assets[0], "ain-other-asset"), ("scene", scene, "ain-other-scene"),
                             ("composed_task", instance, "ct-owned-trial")]:
        report = {"id": id, "resource": reference(record), "created_at": "old", "status": "running",
                  "inspection_type": kind, "operation": "trial"}
        with resources.repository.transaction():
            resources.repository.db.execute("INSERT INTO asset_inspections VALUES(?,?,?,?)",
                (id, record["version_id"], "old", encoded(report).decode()))
            resources.repository.pin("asset_inspection", id, record["version_id"])
            if kind == "composed_task": resources.repository.pin("composed_task_trial", id, record["version_id"])
        pending.append(report)
    scratch = service._create_staging(pending[-1])
    (scratch / "diagnostic.txt").write_text("orphan")
    unknown = service.directory / "request-unowned"; unknown.mkdir()
    (unknown / "keep.txt").write_text("not ours")
    restarted = ComposedTaskService(files, tmp_path, runner=fake_result, capacity=service.capacity)
    for other, record in zip(other_services, [assets[0], scene]):
        assert other.history(record["resource_id"], record["version_id"])["items"][0]["status"] == "running"
    assert client.get("/api/composed-tasks/trials/ain-other-asset").status_code == 404
    assert client.delete("/api/composed-tasks/trials/ain-other-scene").status_code == 404
    recovered = restarted.get_trial("ct-owned-trial")
    assert recovered["status"] == "interrupted" and recovered["staging_cleanup"]["status"] == "completed"
    assert not scratch.exists() and (unknown / "keep.txt").read_text() == "not ours"
    assert [pin["owner_kind"] for pin in resources.incoming(instance["resource_id"])["external_items"]] == ["composed_task_trial"]
    assert client.delete("/api/resources/" + instance["resource_id"]).status_code == 409
    assert client.delete("/api/composed-tasks/trials/ct-owned-trial").status_code == 200
    assert client.delete("/api/resources/" + instance["resource_id"]).status_code == 200


def test_retained_staging_blocks_deletion_and_retry_until_safe_recovery(api, tmp_path):
    client, resources, files, service = api
    task = make_task(client); instance = sample(client, task)["instance"]
    markers = []
    def damage_owner(request, scratch):
        marker = scratch / STAGING_OWNER
        markers.append((marker, marker.read_bytes()))
        marker.write_text("{}")
        return fake_result(request, scratch)
    service.runner = damage_owner
    report = trial(client, instance)
    assert report["staging_cleanup"]["status"] == "retained"
    assert client.delete("/api/composed-tasks/trials/" + report["id"]).status_code == 409
    assert {pin["owner_kind"] for pin in resources.incoming(instance["resource_id"])["external_items"]} == {"asset_inspection", "composed_task_trial"}
    service.runner = lambda *_: pytest.fail("unsafe retained staging must block new work")
    assert client.post("/api/composed-tasks/sample", json={"task": reference(task), "name": "Blocked"}).status_code == 409
    markers[0][0].write_bytes(markers[0][1])
    restarted = ComposedTaskService(files, tmp_path, runner=fake_result, capacity=service.capacity)
    assert restarted.get_trial(report["id"])["staging_cleanup"]["status"] == "completed"
    assert not markers[0][0].parent.exists()
    assert client.delete("/api/composed-tasks/trials/" + report["id"]).status_code == 200


@pytest.mark.parametrize("params", [{"page": 0}, {"page_size": 101}, {"page_size": 0}])
def test_trial_listing_pagination_bounds(api, params):
    assert api[0].get("/api/composed-tasks/trials", params=params).status_code == 422
