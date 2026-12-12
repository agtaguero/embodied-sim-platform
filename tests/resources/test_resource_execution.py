"""Resource compiler boundaries, persistence and real subprocess restoration."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.resource_execution.api import mount_resource_execution_api
from local_platform.resource_execution.service import ResourceExecutionService
from local_platform.resource_execution.template import compile_task, sample_settings
from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import content, reference


@pytest.fixture
def system(tmp_path, execution_capacity):
    resources = ResourceService(tmp_path)
    service = ResourceExecutionService(resources, tmp_path, capacity=execution_capacity)
    app = FastAPI()
    mount_resource_api(app, resources)
    mount_resource_execution_api(app, service)
    with TestClient(app) as client:
        yield resources, service, client
    resources.close()


def template(system):
    return system[1].create_template("Native trial")


def edit_scene(resources, created, update):
    value = content(created["scene"])
    update(value["data"])
    scene = resources.new_version(created["scene"]["resource_id"], created["scene"]["version_id"], value)
    task = content(created["task"])
    task["data"]["scene"] = reference(scene)
    return resources.new_version(created["task"]["resource_id"], created["task"]["version_id"], task)


def test_template_atomic_references_and_capability(system):
    resources, service, client = system
    created = template(system)
    ref = reference(created["task"])
    response = client.post("/api/resource-execution/validate", json=ref)
    assert response.status_code == 200
    assert client.post("/api/resource-execution/templates/panda-push", json={"name": "  "}).status_code == 422
    assert response.json()["native_checked"] is False
    assert len(resources.export(ref["resource_id"])["versions"]) == 6
    assert client.get("/api/resource-execution/templates").json()["execution"]["durable_queue"] is False
    forged = {**ref, "content_sha256": "0" * 64}
    assert client.post("/api/resource-execution/validate", json=forged).status_code == 409


@pytest.mark.parametrize("update", [
    lambda scene: scene["physics"].update(gravity_m_s2=[0., 0., 0.]),
    lambda scene: scene["physics"].update(command="anything"),
    lambda scene: scene["cameras"][0].update(fov_deg=70.),
    lambda scene: scene["lights"][0].update(intensity=2.),
    lambda scene: scene["objects"][0].update(position=[.1, 0., 0.]),
    lambda scene: scene["objects"][1]["parameters"].update(mass_kg=100.),
    lambda scene: scene["objects"][1]["parameters"].update(unused=True),
    lambda scene: scene["objects"][2].update(position=[.4, 0., .025]),
    lambda scene: scene["randomization"][0].update(parameter="yaw"),
    lambda scene: scene["randomization"][0].update(maximum=.6),
])
def test_unsupported_scene_is_rejected_before_worker(system, update):
    resources, service, _ = system
    task = edit_scene(resources, template(system), update)
    service.runner = lambda _: pytest.fail("Rejected configuration must never start a worker")
    with pytest.raises(HTTPException) as exc:
        service.sample(reference(task), 0, "bad")
    assert exc.value.status_code == 422


@pytest.mark.parametrize("field,value", [("success", {"rule": "cube_at_goal"}), ("max_steps", 121),
    ("control_mode", "position_delta"), ("reward", {"rule": "custom_code"}),
    ("initialization", {"mode": "sampled", "parameters": {"ignored": 1}})])
def test_unsupported_task_semantics_rejected(system, field, value):
    resources, service, _ = system
    created = template(system)
    task = content(created["task"])
    task["data"][field] = value
    task = resources.new_version(created["task"]["resource_id"], created["task"]["version_id"], task)
    with pytest.raises(HTTPException):
        service.validate(reference(task))


def test_seeded_sampling_is_bounded_and_constraints_do_not_fall_through(system):
    resources, service, _ = system
    created = template(system)
    _, scene = compile_task(resources, reference(created["task"]))
    assert sample_settings(scene, 42) == sample_settings(scene, 42)
    assert sample_settings(scene, 42) != sample_settings(scene, 43)
    task = edit_scene(resources, created, lambda data: data["constraints"][0].update(value=100.))
    service.runner = lambda _: pytest.fail("Unsatisfiable samples cannot start physics")
    with pytest.raises(HTTPException, match="32"):
        service.sample(reference(task), 42, "impossible")
    assert resources.list(kind="instance")["total"] == 0


@pytest.mark.egl
@pytest.mark.native
def test_native_api_restore_persistence_and_reference_protection(system, tmp_path):
    pytest.importorskip("mujoco")
    resources, service, client = system
    created = template(system)
    response = client.post("/api/resource-execution/instances", json={"task": reference(created["task"]), "seed": 7})
    assert response.status_code == 201, response.text
    sampled = response.json()
    instance = sampled["instance"]
    snapshot = instance["data"]["static_configuration"]["native_snapshot"]
    assert all(item["passed"] for item in sampled["native_validation"]["constraints"])
    assert snapshot["spec"] == "mjSTATE_INTEGRATION" and len(snapshot["values"]) > 20
    assert instance["data"]["initial_state"]["joint_positions"]["robot"]
    ref = reference(instance)
    body = {"instance": ref, "max_steps": 120}
    first = client.post("/api/resource-execution/trials", json=body).json()
    assert first["status"] == "completed", first.get("error")
    assert first["result"]["quality"]["native_success"] is True
    assert first["purpose"] == "configuration_trial"
    assert first["resource_bundle"]["roots"] == [ref]
    # Reopen independent DB/service to verify real persisted state survives process lifetime.
    reopened = ResourceService(tmp_path)
    try:
        restored = ResourceExecutionService(reopened, tmp_path, capacity=service.capacity)
        second = restored.trial(ref, max_steps=120)
        assert second["status"] == "completed", second.get("error")
        assert first["result"]["observations"] == second["result"]["observations"]
        assert restored.get(first["trial_id"])["snapshot_sha256"] == sampled["native_validation"]["snapshot_sha256"]
    finally:
        reopened.close()
    path = "/api/resources/" + ref["resource_id"]
    assert client.delete(path).status_code == 409
    assert len(client.get(path + "/references").json()["external_items"]) == 2
    short = client.post("/api/resource-execution/trials", json={"instance": ref, "max_steps": 1}).json()
    assert short["status"] == "completed" and short["result"]["quality"]["native_success"] is False
    assert short["result"]["termination"] == "time_limit"
    assert client.get("/api/resource-execution/trials", params={"page_size": 1}).json()["total"] == 3
    page = client.get("/api/resource-execution/trials", params={"page": 2**62}).json()
    assert page == {"items": [], "total": 3, "page": 2**62, "page_size": 20}
    for item in (first, second, short):
        assert client.delete("/api/resource-execution/trials/" + item["trial_id"]).status_code == 200
    assert client.delete(path).status_code == 200
    assert not list((tmp_path / "resource-execution").glob("request-*"))


def test_failed_native_sample_has_no_instance_and_trial_failure_is_durable(system):
    resources, service, client = system
    created = template(system)
    def fail(_):
        raise HTTPException(503, "runtime absent")
    service.runner = fail
    with pytest.raises(HTTPException):
        service.sample(reference(created["task"]), 0, "failure")
    assert resources.list(kind="instance")["total"] == 0
    # Hand-authored/copied metadata cannot confer native execution evidence.
    instance = resources.create({"kind": "instance", "name": "declared", "data": {
        "task": reference(created["task"]), "seed": 0, "sampling_method": "saved_state",
        "initial_state": {"joint_positions": {"robot": [0.] * 7}}}})
    response = client.post("/api/resource-execution/trials", json={"instance": reference(instance)})
    assert response.status_code == 409


def test_single_local_worker_gate_and_restart_marks_interrupted(system):
    resources, service, _ = system
    with service._gate():
        with pytest.raises(HTTPException) as exc:
            with service._gate():
                pass
        assert exc.value.status_code == 409
    with resources.repository.transaction():
        service._save({"trial_id": "trial_interrupted", "status": "running"})
    ResourceExecutionService(resources, service.directory.parent, capacity=service.capacity)
    assert service.get("trial_interrupted")["status"] == "interrupted"


def test_resource_export_budget_prevents_oversized_trial_bundle(system):
    resources, _, _ = system
    created = template(system)
    with pytest.raises(HTTPException) as exc:
        resources.export(created["task"]["resource_id"], max_bytes=200)
    assert exc.value.status_code == 413


def test_next_gate_acquisition_recovers_previously_busy_startup(system):
    resources, service, _ = system
    with service._gate():
        with resources.repository.transaction():
            service._save({"trial_id": "trial_busy_startup", "status": "running"})
        other = ResourceExecutionService(resources, service.directory.parent, capacity=service.capacity)
        assert other.get("trial_busy_startup")["status"] == "running"
    with other._gate():
        assert other.get("trial_busy_startup")["status"] == "interrupted"
