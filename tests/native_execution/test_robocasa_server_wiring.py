"""Actual app/manager wiring with isolated storage and synthetic lease consumers."""
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.execution_capacity import CapacityOwnershipError, ExecutionCapacity
from local_platform.integration.execution_profiles import native_execution_requirement
from local_platform.robocasa_execution.io import PROFILE
from local_platform.runs.manager import Manager
from local_platform.app.factory import create_app
from local_platform.vla import control as single_arm
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def app(tmp_path):
    value = create_app(tmp_path)
    yield value
    for connection in (value.state.manager.store.db, value.state.manager.models.db,
                       value.state.resources.repository.db, value.state.data_assets.repository.db):
        connection.close()


def model(identifier, *, status="VALIDATING", profile_field="execution_profile"):
    return {"id": identifier, "name": "Synthetic RoboCasa routing fixture", "algorithm": "pi05-libero",
            "model_kind": "vision_language_action", "status": status, profile_field: PROFILE}


def test_actual_app_mounts_metadata_routes_and_owns_registry_lifecycle(app, monkeypatch):
    manager, service, registry = app.state.manager, app.state.robocasa_execution, app.state.robocasa_models
    assert service is manager.robocasa_execution and service.registry is registry
    assert registry.models is manager.models.legacy and manager.models.legacy.robocasa_registry is registry
    events = []
    original_start, original_close = registry.start, registry.close

    def start():
        assert manager.compute_lock.snapshot()["status"] == "ready"
        events.append("start")
        original_start()

    def close():
        assert manager.compute_lock.snapshot()["status"] == "draining"
        events.append("close")
        original_close()

    def forbidden(*args, **kwargs):
        pytest.fail("Metadata GET attempted native/model execution")

    monkeypatch.setattr(registry, "start", start)
    monkeypatch.setattr(registry, "close", close)
    monkeypatch.setattr(registry, "submit", forbidden)
    monkeypatch.setattr(app.state.robocasa_serial_execution, "freeze", forbidden)
    with authenticated_client(app) as client:
        response = client.get("/api/robocasa-executions/options")
        assert response.status_code == 200, response.text
        options = response.json()
        assert options["execution_profile"] == PROFILE
        assert set(options["protocol_ids"]) == {"robocasa-target50-pretrain.v2", "robocasa-target50-target.v2"}
        assert options["plans"]["items"] == [] and options["capacity"]["status"] == "ready"
        assert options["models"]["configured"] is False and not options["models"]["items"][0]["can_validate"]
        assert options["models"]["items"][0]["algorithm"] == "pi05-libero"
        assert options["official_score_available"] is False
        assert client.get("/api/robocasa-executions").json()["total"] == 0
        assert client.get("/api/robocasa-executions/missing").status_code == 404
        assert client.get("/api/robocasa-executions/options?limit=101").status_code == 422
        assert registry.thread.is_alive()
        assert manager.models.legacy.robotwin_registry is app.state.robotwin_models
    assert events == ["start", "close"] and not registry.thread.is_alive()
    assert not manager._started and not manager.execution_leases


def test_restart_routes_robo_casa_validation_recovery_to_its_registry(app):
    manager = app.state.manager
    native = model("a" * 16)
    generic = {"id": "b" * 16, "name": "Single-arm interrupted fixture", "algorithm": "pi05-libero",
               "status": "VALIDATING", "model_kind": "vision_language_action",
               "io_profile_id": "libero-raw-two-camera-v1"}
    for record in (native, generic):
        manager.models._save("models", record)
    with authenticated_client(app) as client:
        result = client.get(f"/api/robocasa-executions/models/{native['id']}")
        assert result.status_code == 200
        assert result.json()["status"] == "BLOCKED" and result.json()["validation_stage"] == "interrupted"
        assert manager.models.model(generic["id"])["status"] == "REJECTED"
        assert manager.models.model(native["id"])["execution_profile"] == PROFILE


def test_public_model_versions_use_robocasa_readiness_without_rewriting_historical_record(app):
    manager = app.state.manager
    original = model("c" * 16, status="READY")
    manager.models._save("models", original)
    with authenticated_client(app) as client:
        public = client.get("/api/models").json()["items"]
        record = next(item for item in public if item["id"] == original["id"])
        assert record["algorithm"] == "pi05-libero" and record["execution_profile"] == PROFILE
        assert record["status"] == "BLOCKED" and record["qualified_status"] == "READY"
        assert client.get(f"/api/models/{original['id']}").json() == record
        assert client.get(f"/api/robocasa-executions/models/{original['id']}").json() == record
        assert manager.models.legacy._get("models", original["id"]) == original


def test_qualification_routes_preserve_other_pi05_profiles_and_reject_command_injection(app, monkeypatch):
    manager, registry = app.state.manager, app.state.robocasa_models
    submitted = []
    monkeypatch.setattr(registry, "submit", lambda name=None: submitted.append(name) or {"status": "VALIDATING", "name": name})
    with authenticated_client(app) as client:
        response = client.post("/api/robocasa-executions/models/validate", json={"name": "Explicit RoboCasa check"})
        assert response.status_code == 202 and submitted == ["Explicit RoboCasa check"]
        for payload in ({"command": ["python"]}, {"binding_path": "/tmp/arbitrary"}, {"name": "x" * 121}):
            assert client.post("/api/robocasa-executions/models/validate", json=payload).status_code == 422
        native = model("d" * 16)
        other = {**model("e" * 16), "execution_profile": "robotwin-aloha-agilex-joint.v1"}
        generic = {**model("f" * 16), "execution_profile": "libero-raw-two-camera-v1"}
        for record in (native, other, generic):
            manager.models._save("models", record)
        response = client.post(f"/api/models/{native['id']}/cancel-validation")
        assert response.status_code == 200 and response.json()["validation_stage"] == "cancelled"
        assert response.json()["status"] == "BLOCKED"
        other_public = manager.models.model(other["id"])
        assert {key: value for key, value in other_public.items() if key != "training_provenance"} == other
        assert other_public["training_provenance"]["track"] == "cotrain_unspecified"
        assert manager.models.legacy._get("models", other["id"]) == other
        assert manager.models.model(generic["id"]) == generic
        assert client.post(f"/api/robocasa-executions/models/{other['id']}/cancel").status_code == 409
        assert client.post(f"/api/robocasa-executions/models/{generic['id']}/cancel").status_code == 409
        assert client.post(f"/api/models/{other['id']}/cancel-validation").json()["validation_stage"] == "cancelled"
        assert client.post(f"/api/models/{generic['id']}/cancel-validation").json()["status"] == "REJECTED"


@pytest.mark.parametrize("field", ["execution_profile", "io_profile_id"])
def test_every_single_arm_entry_rejects_either_robocasa_profile_before_manifests_or_queue(app, monkeypatch, field):
    from local_platform.models import control as model_control
    manager = app.state.manager
    record = model("1" * 16, status="READY", profile_field=field)
    manager.models._save("models", record)

    def forbidden(*args, **kwargs):
        pytest.fail("RoboCasa profile reached a generic manifest/probe/queue")

    monkeypatch.setattr(model_control, "bounded_json", forbidden)
    monkeypatch.setattr(single_arm, "runtime_identity", forbidden)
    monkeypatch.setattr(manager, "submit", forbidden)
    monkeypatch.setattr(app.state.robocasa_serial_execution, "freeze", forbidden)
    assert "RoboCasa" in native_execution_requirement(record)
    assert not single_arm.owns_model(record)
    with pytest.raises(HTTPException) as error:
        manager.models.evaluation_binding(record["id"])
    assert error.value.status_code == 409 and "RoboCasa" in error.value.detail
    with pytest.raises(RuntimeError, match="RoboCasa"):
        manager.models.policy_config({"execution_binding": {"policy": {"model_id": record["id"]}}})
    with pytest.raises(ValueError, match="RoboCasa"):
        single_arm.evaluation_protocol(record)
    with authenticated_client(app) as client:
        response = client.post("/api/evaluations", json={"model_id": record["id"]})
        assert response.status_code in {404, 405}
    assert not (manager.directory / "models" / record["id"] / "manifest.json").exists()


def test_profile_guard_keeps_the_existing_single_arm_family_available():
    generic = {"algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY",
               "execution_profile": "libero-raw-two-camera-v1", "io_profile_id": "libero-raw-two-camera-v1"}
    assert native_execution_requirement(generic) is None
    assert single_arm.owns_model(generic)


class SyntheticNativeService:
    def __init__(self, manager):
        self.manager, self.calls, self.blocked, self.prepare_error = manager, [], False, None

    def get(self, identifier):
        return {"id": identifier, "deleted": False}

    def prepare_run(self, run_id):
        self.calls.append(("prepare", run_id))
        assert len(self.manager.execution_fds(run_id)) == 2
        if self.prepare_error:
            raise self.prepare_error

    def execute_environment(self, run_id):
        self.calls.append(("execute", run_id))
        self.manager.store.update(run_id, status="running")
        self.manager.store.update(run_id, status="succeeded")

    def assert_stopped(self, run_id):
        self.calls.append(("cleanup", run_id))
        assert self.manager.compute_lock.claim("run", "competing-worker", timeout=0) is None
        if self.blocked:
            raise RuntimeError("Synthetic RoboCasa policy group is still alive")
        self.manager.processes.pop(run_id, None)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    value = Manager(tmp_path)
    value.compute_lock.start()
    value._started = True
    value.robocasa_serial_execution = SyntheticNativeService(value)
    value.robotwin_serial_execution = SyntheticNativeService(value)
    monkeypatch.setattr(value, "policy_session", lambda *_: pytest.fail("Native seed stream entered generic policy session"))
    monkeypatch.setattr(value, "execute_environment", lambda *_: pytest.fail("Native seed stream entered generic worker"))
    monkeypatch.setattr(value, "terminate", lambda process: setattr(process, "terminated", True))
    try:
        yield value
    finally:
        value.robocasa_serial_execution.blocked = value.robotwin_serial_execution.blocked = False
        value.close()
        value.store.db.close()
        value.models.db.close()


def queued(manager, source="robocasa_serial_native"):
    run, _ = manager.store.create({"source_kind": source, "purpose": "model_evaluation",
                                  source.removesuffix("_native") + "_execution_id": "synthetic-execution",
                                  "benchmark_id": "robocasa" if source == "robocasa_serial_native" else "robotwin",
                                  "task_id": "synthetic-task"}, {}, None)
    return run["id"]


def test_manager_routes_robocasa_directly_and_releases_capacity_only_after_its_cleanup(manager):
    identifier = queued(manager)
    manager.execute(identifier)
    assert manager.robocasa_serial_execution.calls == [("prepare", identifier), ("execute", identifier), ("cleanup", identifier)]
    assert manager.robotwin_serial_execution.calls == []
    assert manager.store.get(identifier)["status"] == "succeeded"
    assert not manager.execution_leases and not manager._pending_execution_cleanup
    assert manager.compute_lock.snapshot()["active"] == []
    # The generalized release path must still select the bilateral service independently.
    bilateral = queued(manager, "robotwin_serial_native")
    manager.execute(bilateral)
    assert manager.robotwin_serial_execution.calls == [("prepare", bilateral), ("execute", bilateral), ("cleanup", bilateral)]
    assert len(manager.robocasa_serial_execution.calls) == 3


def test_manager_preparation_failure_still_confirms_empty_native_cleanup(manager):
    identifier = queued(manager)
    manager.robocasa_serial_execution.prepare_error = ValueError("Frozen RoboCasa runtime changed")
    with pytest.raises(ValueError, match="runtime changed"):
        manager.execute(identifier)
    assert manager.robocasa_serial_execution.calls == [("prepare", identifier), ("cleanup", identifier)]
    assert not manager.execution_leases and not manager._pending_execution_cleanup
    assert not manager.compute_lock.snapshot()["active"]


def test_robocasa_cleanup_failure_holds_owner_capacity_and_delete_barrier_until_retry(manager):
    identifier = queued(manager)
    manager.robocasa_serial_execution.blocked = True
    manager.processes[identifier] = SimpleNamespace(terminated=False)
    with pytest.raises(RuntimeError, match="still alive"):
        manager.execute(identifier)
    lease = manager.execution_leases[identifier]
    lease.assert_current()
    assert identifier in manager._pending_execution_cleanup and identifier in manager.processes
    assert manager.compute_lock.claim("run", "cannot-start", timeout=0) is None
    with pytest.raises(HTTPException) as error:
        manager.delete(identifier)
    assert error.value.status_code == 409
    with pytest.raises(RuntimeError, match="still alive"):
        manager.close()
    assert manager._started and manager.compute_lock.snapshot()["status"] == "draining"
    assert identifier in manager.execution_leases and identifier in manager._pending_execution_cleanup
    replacement = ExecutionCapacity(manager.directory)
    try:
        with pytest.raises(CapacityOwnershipError):
            replacement.start()
    finally:
        replacement.close()
    manager.robocasa_serial_execution.blocked = False
    manager.close()
    assert not manager._started and not manager.execution_leases and not manager._pending_execution_cleanup
    assert not manager.processes and manager.robotwin_serial_execution.calls == []
