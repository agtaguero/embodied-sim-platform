"""Synthetic model-entry lifecycle tests; these are not real-model acceptance.

Registry databases, asynchronous dispatch, and execution-capacity leases are real.
The probe/provider is deliberately fabricated to isolate control-plane boundaries.
"""
import hashlib
import json
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.external_policy import ExternalCleanupPending, ExternalSessions
from local_platform.external_policy.protocol import write_private
from local_platform.model_entry import control as controls
from local_platform.model_entry import validation as validations_module
from local_platform.model_entry.api import mount_external_models_api
from local_platform.model_entry.cleanup import ExternalCleanup
from local_platform.model_entry.control import VersionedModels
from local_platform.model_entry.validation import ExternalValidations
from local_platform.model_registry import Registry, mount_model_registry_api
from tests.control_plane.authenticated import authenticated_client

IDENTITY = "9" * 64


def descriptor():
    return {"schema_version": "external-policy-model.v1", "algorithm": "pi05-libero",
            "release_id": "synthetic-release-1", "weights_sha256": "a" * 64,
            "input_profile": "robot-observation-v1", "output_profile": "robot-action-v1",
            "prediction_horizon": 4, "execution_horizon": 2,
            "targets": ["libero-panda-osc-v1"], "weights_attestation": "provider_declared"}


def wait_for(predicate, timeout=5):
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(.005)
    raise AssertionError(f"Condition did not become true: {last!r}")


def terminal(service, identifier):
    return wait_for(lambda: (value if (value := service.get(identifier))["status"]
                            in validations_module.TERMINAL else None))


class SyntheticProvider:
    def __init__(self):
        self.confirmed = set()
        self.close_calls = []

    def close(self, identifier):
        self.close_calls.append(identifier)
        if identifier not in self.confirmed:
            raise RuntimeError("Synthetic provider has not confirmed worker release")
        return {"id": identifier, "state": "CLOSED"}


class LegacyModels:
    def __init__(self):
        self.calls = []
        self.marker = object()

    def list(self, table="models"):
        self.calls.append(("list", table))
        return [{"id": "legacy", "table": table}]

    def model(self, identifier):
        self.calls.append(("model", identifier))
        return {"id": identifier, "legacy": True}

    def evaluation_binding(self, *args):
        self.calls.append(("evaluation_binding", args))
        return {"legacy": args}

    def policy_config(self, run):
        self.calls.append(("policy_config", run))
        return {"legacy_config": True}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    identity = [IDENTITY]
    monkeypatch.setattr(controls, "consumer_identity", lambda: identity[0])
    monkeypatch.setattr(validations_module, "consumer_identity", lambda: identity[0])
    registry = Registry(tmp_path / "registry")
    family = registry.create_family("Synthetic lifecycle test model")
    version = registry.create_version(family["id"], name="Synthetic r1", descriptor=descriptor(), expected_revision=1)
    deploy = registry.create_deployment(version["id"], endpoint_url="http://127.0.0.1:8100",
                                        auth_env_var="SYNTHETIC_PROVIDER_TOKEN", expected_revision=0)
    capacity = ExecutionCapacity(tmp_path / "capacity").start()
    sessions = ExternalSessions(tmp_path / "sessions")
    provider = SyntheticProvider()
    monkeypatch.setattr(sessions, "_client", lambda _: provider)
    cleanup = ExternalCleanup(sessions, capacity)
    cleanup.start()
    validations = ExternalValidations(tmp_path, registry, sessions, capacity, cleanup)
    legacy = LegacyModels()
    wrapper = VersionedModels(legacy, registry, sessions, validations, cleanup)
    pending_ids = []

    def pending(identifier="synthetic-session-0001"):
        pending_ids.append(identifier)
        write_private(sessions._path(identifier), {"id": identifier, "state": "CLOSING",
                      "external_service": {"endpoint": deploy["endpoint_url"], "auth_env": deploy["auth_env_var"]}})
        return identifier

    def passing_probe(job, cancelled):
        return {"synthetic_test_fixture": True, "native_task_success_evaluated": False}, {"synthetic_fixture": True}

    monkeypatch.setattr(validations, "_probe", passing_probe)
    value = SimpleNamespace(registry=registry, family=family, version=version, deployment=deploy,
                            capacity=capacity, sessions=sessions, provider=provider, cleanup=cleanup,
                            validations=validations, wrapper=wrapper, legacy=legacy, identity=identity,
                            pending=pending, pending_ids=pending_ids, directory=tmp_path)
    try:
        yield value
    finally:
        provider.confirmed.update(pending_ids)
        validations.close()
        cleanup.close()
        registry.close()
        capacity.close()


def admit(h):
    return h.registry.record_validation(h.version["id"], h.deployment["id"],
        consumer_runtime_identity=h.identity[0], passed=True, checks={"synthetic_fixture": True})


def test_wrapper_delegates_legacy_and_exposes_every_immutable_version(harness):
    h = harness
    assert h.wrapper.marker is h.legacy.marker
    assert h.wrapper.model("legacy") == {"id": "legacy", "legacy": True}
    assert h.wrapper.evaluation_binding("legacy", "task", 2, 3) == {"legacy": ("legacy", "task", 2, 3)}
    run = {"execution_binding": {"policy": {"model_id": "legacy"}}}
    assert h.wrapper.policy_config(run) == {"legacy_config": True}
    second = h.registry.create_version(h.family["id"], name="r2", descriptor=descriptor(), expected_revision=2)
    assert {item["id"] for item in h.wrapper.list()} == {"legacy", h.version["id"], second["id"]}
    assert h.wrapper.list("training_jobs") == [{"id": "legacy", "table": "training_jobs"}]
    assert h.wrapper.model(second["id"])["status"] == "UNVERIFIED"


def frozen_run(h):
    from local_platform.integration import resolve_binding
    from local_platform.runners.libero import TASK_IDS
    fixed = h.wrapper.evaluation_binding(h.version["id"])
    fixed["integration_plan"] = resolve_binding(h.wrapper.model(h.version["id"]),
        {"id": TASK_IDS[0], "benchmark_id": "libero", "suite": "libero_10"})
    return {"id": "test-run", "_policy_epoch": "test-epoch", "execution_binding": {"policy": fixed}}


def test_external_admission_freezes_release_deployment_validation_and_scope(harness):
    h = harness
    with pytest.raises(HTTPException) as failure:
        h.wrapper.evaluation_binding(h.version["id"])
    assert failure.value.status_code == 409
    report = admit(h)
    run = frozen_run(h)
    fixed = run["execution_binding"]["policy"]
    config = h.wrapper.policy_config(run)
    assert fixed["validation_id"] == report["id"]
    assert fixed["runtime"]["consumer_sha256"] == IDENTITY
    assert fixed["model_version"]["descriptor"] == descriptor()
    assert config["external_service"] == {"endpoint": h.deployment["endpoint_url"], "auth_env": "SYNTHETIC_PROVIDER_TOKEN"}
    assert config["scope"]["run_id"] == run["id"] and config["scope"]["policy_epoch"] == "test-epoch"
    assert config["binding"]["policy_adapter_release_id"] == "synthetic-release-1"
    assert config["model_identity"] == fixed and config["validation"]["report_kind"] == "protocol_io"
    h.registry.update_family(h.family["id"], expected_revision=2, name="A display rename")
    assert h.wrapper.policy_config(run)["model_version"] == fixed["model_version"]


@pytest.mark.parametrize("mutation", ["deployment", "runtime", "validation"])
def test_frozen_plan_rejects_new_deployment_runtime_or_validation(harness, mutation):
    h = harness
    admit(h)
    run = frozen_run(h)
    if mutation == "deployment":
        latest = h.registry.create_deployment(h.version["id"], endpoint_url="http://127.0.0.1:8101",
                                              expected_revision=1, auth_env_var="SYNTHETIC_PROVIDER_TOKEN")
        h.registry.record_validation(h.version["id"], latest["id"], consumer_runtime_identity=IDENTITY,
                                      passed=True, checks={"synthetic_fixture": True})
    elif mutation == "runtime":
        h.identity[0] = "8" * 64
    else:
        admit(h)
    with pytest.raises((HTTPException, RuntimeError)):
        h.wrapper.policy_config(run)


def test_consumer_identity_uses_logical_source_paths_and_changes_with_code(tmp_path, monkeypatch):
    roots = [tmp_path / "host-checkout", tmp_path / "container-mount"]
    files = {name.removeprefix("local_platform/"): "# synthetic consumer entry\n" for name in controls.CONSUMER_ENTRIES}
    files["models/policy_client.py"] = "from local_platform.rpc import policy_v2_pb2\n"
    files.update({"__init__.py": "", "rpc/__init__.py": "", "rpc/policy_v2_pb2.py": "# generated fixture\n",
                  "native/__init__.py": "", "native/source_identity.py": "# closure algorithm fixture\n"})
    for root in roots:
        for name, text in files.items():
            path = root / "local_platform" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    monkeypatch.setattr(controls, "ROOT", roots[0])
    original = controls.consumer_identity()
    monkeypatch.setattr(controls, "ROOT", roots[1])
    assert controls.consumer_identity() == original
    # Imported code is bound through the closure, not only the listed entries.
    (roots[1] / "local_platform/rpc/policy_v2_pb2.py").write_text("# regenerated fixture\n")
    assert controls.consumer_identity() != original


def test_submit_requires_started_dispatcher_and_no_metadata_grants_ready(harness):
    h = harness
    with pytest.raises(HTTPException) as failure:
        h.validations.submit(h.version["id"], h.deployment["id"])
    assert failure.value.status_code == 503
    assert h.wrapper.model(h.version["id"])["status"] == "UNVERIFIED"
    assert h.registry.latest_validation(h.version["id"]) is None


def test_async_idempotency_does_not_repeat_forward_and_rejects_binding_changes(harness, monkeypatch):
    h, entered, finish, calls = harness, threading.Event(), threading.Event(), []
    def probe(job, cancelled):
        calls.append(job["id"])
        entered.set()
        assert finish.wait(5)
        return {"synthetic_test_fixture": True}, {"synthetic_fixture": True}
    monkeypatch.setattr(h.validations, "_probe", probe)
    h.validations.start()
    try:
        first = h.validations.submit(h.version["id"], h.deployment["id"], "same-request")
        assert entered.wait(5)
        assert h.validations.submit(h.version["id"], h.deployment["id"], "same-request")["id"] == first["id"]
        latest = h.registry.create_deployment(h.version["id"], endpoint_url="http://127.0.0.1:8101", expected_revision=1)
        with pytest.raises(HTTPException) as failure:
            h.validations.submit(h.version["id"], latest["id"], "same-request")
        assert failure.value.status_code == 409
        h.identity[0] = "8" * 64
        with pytest.raises(HTTPException):
            h.validations.submit(h.version["id"], h.deployment["id"], "same-request")
        h.identity[0] = IDENTITY
    finally:
        finish.set()
    done = terminal(h.validations, first["id"])
    assert done["status"] == "PASSED" and done["scope"] == "protocol_io_only"
    assert not done["native_task_success_evaluated"]
    assert h.validations.submit(h.version["id"], h.deployment["id"], "same-request") == done
    assert calls == [first["id"]]
    assert h.registry.latest_validation(h.version["id"])["passed"]


def test_queued_cancellation_never_claims_or_runs_probe(harness, monkeypatch):
    h = harness
    blocker = h.capacity.claim("test", "blocked")
    monkeypatch.setattr(h.validations, "_probe", lambda *_: pytest.fail("Cancelled queue must not forward"))
    h.validations.start()
    try:
        job = h.validations.submit(h.version["id"], h.deployment["id"])
        cancelled = h.validations.cancel(job["id"])
    finally:
        blocker.release()
    wait_for(lambda: h.capacity.snapshot()["active_count"] == 0)
    assert h.validations.get(job["id"]) == cancelled
    assert h.registry.latest_validation(h.version["id"]) is None


@pytest.mark.parametrize("completion", ["return", "error", "cleanup_pending"])
def test_running_cancel_race_preserves_terminal_receipt(harness, monkeypatch, completion):
    h, entered, finish = harness, threading.Event(), threading.Event()
    session_id = h.pending() if completion == "cleanup_pending" else None
    def probe(job, cancelled):
        entered.set()
        assert finish.wait(5)
        if completion == "cleanup_pending":
            raise ExternalCleanupPending([session_id])
        if completion == "error":
            raise RuntimeError("Synthetic error after cancellation")
        return {"synthetic_test_fixture": True}, {"synthetic_fixture": True}
    monkeypatch.setattr(h.validations, "_probe", probe)
    h.validations.start()
    try:
        job = h.validations.submit(h.version["id"], h.deployment["id"])
        assert entered.wait(5)
        receipt = h.validations.cancel(job["id"])
    finally:
        finish.set()
    if session_id:
        wait_for(lambda: h.validations.get(job["id"]).get("cleanup_pending"))
    else:
        wait_for(lambda: h.capacity.snapshot()["active_count"] == 0)
    done = h.validations.get(job["id"])
    assert {key: done[key] for key in ("status", "finished_at", "error")} == {
        key: receipt[key] for key in ("status", "finished_at", "error")}
    assert h.registry.latest_validation(h.version["id"]) is None
    if session_id:
        assert h.capacity.snapshot()["active_count"] == 1
        assert h.capacity.claim("test", "must-remain-blocked", timeout=0) is None
        h.provider.confirmed.add(session_id)
        h.cleanup._reconcile()
        assert not h.validations.get(job["id"])["cleanup_pending"]
        assert h.capacity.snapshot()["active_count"] == 0


def test_passed_cancel_is_idempotent_and_runtime_change_during_probe_rejects(harness, monkeypatch):
    h = harness
    h.validations.start()
    first = h.validations.submit(h.version["id"], h.deployment["id"])
    passed = terminal(h.validations, first["id"])
    assert passed["status"] == "PASSED"
    assert h.validations.cancel(first["id"]) == passed
    def changed(job, cancelled):
        h.identity[0] = "8" * 64
        return {"synthetic_test_fixture": True}, {"synthetic_fixture": True}
    monkeypatch.setattr(h.validations, "_probe", changed)
    second = h.validations.submit(h.version["id"], h.deployment["id"])
    failed = terminal(h.validations, second["id"])
    assert failed["status"] == "FAILED" and "客户端" in failed["error"]
    assert not h.registry.latest_validation(h.version["id"])["passed"]
    assert h.wrapper.model(h.version["id"])["status"] == "UNVERIFIED"


def test_restart_interrupts_unfinished_jobs_without_repeating_probe(harness, monkeypatch):
    h = harness
    request = {"version_id": h.version["id"], "deployment_id": h.deployment["id"],
               "model_content_sha256": h.version["content_sha256"],
               "deployment_content_sha256": h.deployment["content_sha256"], "consumer_runtime_identity": IDENTITY}
    digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    for status in ["QUEUED", "RUNNING", "CANCELLED"]:
        row = {"id": "ev_restart_" + status, **request, "status": status, "created_at": "fixture-time",
               "started_at": None, "finished_at": "terminal-time" if status == "CANCELLED" else None,
               "report": None, "error": "original-cancel" if status == "CANCELLED" else None}
        with h.validations.db:
            h.validations.db.execute("INSERT INTO jobs VALUES(?,?,?,?)", (row["id"], status, digest, json.dumps(row)))
    monkeypatch.setattr(h.validations, "_probe", lambda *_: pytest.fail("Restart must not repeat forward"))
    h.validations.start()
    for status in ["QUEUED", "RUNNING"]:
        record = h.validations.get("ev_restart_" + status)
        assert record["status"] == "INTERRUPTED"
        assert h.validations.submit(h.version["id"], h.deployment["id"], status)["id"] == record["id"]
    cancelled = h.validations.get("ev_restart_CANCELLED")
    assert cancelled["status"] == "CANCELLED" and cancelled["finished_at"] == "terminal-time"
    assert cancelled["error"] == "original-cancel"
    assert h.capacity.snapshot()["active_count"] == 0
    assert h.registry.latest_validation(h.version["id"]) is None


def test_unconfirmed_external_close_holds_real_capacity_until_receipt(harness, monkeypatch):
    h = harness
    session_id = h.pending()
    monkeypatch.setattr(h.validations, "_probe", lambda *_: (_ for _ in ()).throw(ExternalCleanupPending([session_id])))
    h.validations.start()
    job = h.validations.submit(h.version["id"], h.deployment["id"])
    done = terminal(h.validations, job["id"])
    assert done["status"] == "FAILED" and done["cleanup_pending"]
    snapshot = h.capacity.snapshot()
    assert snapshot["active_count"] == 1 and snapshot["active"][0]["scope"] == "external_model_validation"
    assert snapshot["active"][0]["run_id"] == job["id"]
    assert h.capacity.claim("test", "blocked-by-external-cleanup", timeout=0) is None
    h.cleanup._reconcile()
    assert h.capacity.snapshot()["active_count"] == 1
    h.provider.confirmed.add(session_id)
    h.cleanup._reconcile()
    assert not h.validations.get(job["id"])["cleanup_pending"]
    assert not h.validations.list(version_id=h.version["id"])["items"][0]["cleanup_pending"]
    assert h.capacity.snapshot()["active_count"] == 0
    available = h.capacity.claim("test", "cleanup-complete", timeout=0)
    assert available is not None
    available.release()


def test_restart_pending_ledger_rebuilds_exclusive_capacity_and_close_retains_it(tmp_path, monkeypatch):
    sessions = ExternalSessions(tmp_path)
    provider = SyntheticProvider()
    monkeypatch.setattr(sessions, "_client", lambda _: provider)
    identifier = "synthetic-restart-session"
    write_private(sessions._path(identifier), {"id": identifier, "state": "CLOSING",
                  "external_service": {"endpoint": "http://127.0.0.1:8100", "auth_env": "SYNTHETIC_TOKEN"}})
    capacity = ExecutionCapacity(tmp_path / "capacity").start()
    cleanup = ExternalCleanup(sessions, capacity)
    try:
        cleanup.start()
        snapshot = capacity.snapshot()
        assert snapshot["active_count"] == 1
        assert snapshot["active"][0]["scope"] == "external_session_cleanup"
        assert capacity.claim("test", "restart-still-blocked", timeout=0) is None
        with pytest.raises(RuntimeError, match="尚未确认关闭"):
            cleanup.close()
        assert capacity.snapshot()["active_count"] == 1
        for lease, _ in cleanup.held.values():
            lease.assert_current()
    finally:
        provider.confirmed.add(identifier)
        cleanup.close()
        capacity.close()
    assert sessions.cleanup_confirmed(identifier)


def test_discovery_returns_only_declaration_and_jobs_api_is_observable(harness, monkeypatch):
    import local_platform.external_policy as external
    h = harness
    calls = []
    class DeclarationClient:
        def __init__(self, endpoint, auth_env):
            calls.append((endpoint, auth_env))
        def describe_model(self):
            return descriptor()
    monkeypatch.setattr(external, "ExternalControlClient", DeclarationClient)
    app = FastAPI()
    mount_external_models_api(app, h.validations)
    mount_model_registry_api(app, h.registry, validate=h.validations.submit, current_identity=lambda: IDENTITY)
    h.validations.start()
    with authenticated_client(app) as client:
        response = client.post("/api/external-model-services/describe", json={
            "endpoint_url": "http://127.0.0.1:8100/", "auth_env_var": "SYNTHETIC_PROVIDER_TOKEN"})
        assert response.status_code == 200, response.text
        assert response.json()["readiness"] == "DECLARED" and not response.json()["protocol_io_checked"]
        assert calls == [("http://127.0.0.1:8100", "SYNTHETIC_PROVIDER_TOKEN")]
        assert h.registry.latest_validation(h.version["id"]) is None
        assert h.wrapper.model(h.version["id"])["status"] == "UNVERIFIED"
        queued = client.post(f"/api/model-registry/versions/{h.version['id']}/validate",
                             json={"deployment_id": h.deployment["id"]}, headers={"Idempotency-Key": "api-job"})
        assert queued.status_code == 202
        done = terminal(h.validations, queued.json()["id"])
        assert client.get("/api/external-model-validations/" + done["id"]).json() == done
        page = client.get("/api/external-model-validations", params={"version_id": h.version["id"], "page_size": 1}).json()
        assert page["total"] == 1 and page["items"][0]["id"] == done["id"]
        far = client.get("/api/external-model-validations", params={"version_id": h.version["id"], "page": 2**62}).json()
        assert far == {"items": [], "total": 1, "pages": 1, "page": 2**62, "page_size": 20}
        assert client.post("/api/external-model-validations/" + done["id"] + "/cancel").json() == done
        assert client.get("/api/external-model-validations", params={"page_size": 101}).status_code == 422
        assert client.post("/api/external-model-services/describe", json={
            "endpoint_url": "http://remote.invalid:8100", "auth_env_var": "SYNTHETIC_PROVIDER_TOKEN"}).status_code == 409
        assert len(calls) == 1
        assert client.post("/api/external-model-services/describe", json={
            "endpoint_url": "http://127.0.0.1:8100", "auth_env_var": "SYNTHETIC_PROVIDER_TOKEN", "token": "secret"}).status_code == 422


def test_server_wires_registry_validation_and_legacy_models(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "module-default"))
    from local_platform.app.factory import create_app
    monkeypatch.setattr(controls, "consumer_identity", lambda: IDENTITY)
    monkeypatch.setattr(validations_module, "consumer_identity", lambda: IDENTITY)
    app = create_app(tmp_path / "server")
    manager = app.state.manager
    assert isinstance(manager.models, VersionedModels)
    monkeypatch.setattr(app.state.external_validations, "_probe", lambda *_: (
        {"synthetic_test_fixture": True}, {"synthetic_fixture": True}))
    try:
        with authenticated_client(app) as client:
            manager.models.legacy._save("models", {"id": "legacy-kept", "name": "Legacy model",
                "model_kind": "vision_language_action", "algorithm": "pi05-libero", "status": "UNVERIFIED"})
            family = client.post("/api/model-registry/families", json={"name": "Server synthetic"}).json()
            response = client.post(f"/api/model-registry/families/{family['id']}/versions",
                json={"name": "r1", "descriptor": descriptor(), "expected_revision": 1})
            assert response.status_code == 201, response.text
            version = response.json()
            deploy = client.post(f"/api/model-registry/versions/{version['id']}/deployments", json={
                "endpoint_url": "http://127.0.0.1:8100", "auth_env_var": "SYNTHETIC_PROVIDER_TOKEN", "expected_revision": 0}).json()
            assert {item["id"] for item in client.get("/api/models").json()["items"]} == {"legacy-kept", version["id"]}
            assert client.get("/api/models/legacy-kept").json()["algorithm"] == "pi05-libero"
            assert client.get("/api/models/" + version["id"]).json()["status"] == "UNVERIFIED"
            job = client.post(f"/api/model-registry/versions/{version['id']}/validate",
                              json={"deployment_id": deploy["id"]})
            assert job.status_code == 202, job.text
            done = terminal(app.state.external_validations, job.json()["id"])
            assert done["status"] == "PASSED"
            assert client.get("/api/models/" + version["id"]).json()["status"] == "READY"
            wait_for(lambda: manager.compute_lock.snapshot()["active_count"] == 0)
        assert not manager.models.validations.thread.is_alive()
        assert not manager.models.cleanup.thread.is_alive()
        assert manager.compute_lock.snapshot()["status"] == "unavailable"
    finally:
        # These legacy metadata connections intentionally outlive Manager.close.
        manager.store.db.close()
        manager.models.legacy.db.close()


# Reuse the real authenticated HTTP host and its explicitly synthetic worker.


def test_real_probe_admits_unverified_candidate_only_after_two_wire_episodes_and_close(tmp_path, monkeypatch, external_policy_sessions_serve):
    """Actual _probe/HTTP/worker/V2 flow; arrays and model are synthetic, not native acceptance."""
    import numpy as np
    from local_platform.models.policy_client import PolicyClientV2
    from local_platform.integration import checkpoint_mapping as checkpoint_bridge
    from local_platform.integration.native_profile import OBSERVATIONS

    # Use a real supported catalog identity for the public declaration while
    # keeping the implementation explicitly synthetic through the test factory.
    from tests.models.test_external_policy_sessions import descriptor as service_descriptor
    monkeypatch.setattr("tests.models.test_external_policy_sessions.descriptor",
                        lambda: {**service_descriptor(), "algorithm": "pi05-libero"})
    host, provider, config = external_policy_sessions_serve()
    fixture = tmp_path / "explicit-synthetic-observation.npz"
    native = {name: np.zeros(shape, dtype=dtype) for name, (dtype, shape) in OBSERVATIONS.items()}
    native["robot0_eef_pos"][:] = [0., 0., .5]
    native["robot0_eef_quat"][:] = [0., 0., 0., 1.]
    native["robot0_gripper_qpos"][:] = [.02, -.02]
    np.savez(fixture, **native)
    fixture_sha = hashlib.sha256(fixture.read_bytes()).hexdigest()
    metadata = {"sha256": fixture_sha, "instruction": "Synthetic protocol fixture: move a block",
                "synthetic_test_fixture": True, "native_environment_capture": False}
    fixture.with_suffix(".json").write_text(json.dumps(metadata))
    monkeypatch.setenv("SIM_PLATFORM_MODEL_VALIDATION_FIXTURE", str(fixture))
    # Keep fixture provenance accurate while retaining the real physical conversion.
    monkeypatch.setattr(checkpoint_bridge, "SOURCE_REFERENCE", {
        **checkpoint_bridge.SOURCE_REFERENCE, "fixture_sha256": fixture_sha,
        "measurement": "Explicit synthetic test arrays; no simulator or native model"})
    monkeypatch.setattr(validations_module, "consumer_identity", lambda: IDENTITY)
    registry = Registry(tmp_path / "registry")
    family = registry.create_family("Explicit synthetic wire probe")
    version = registry.create_version(family["id"], name="Unverified candidate",
                                       descriptor=host.descriptor, expected_revision=1)
    deployment = registry.create_deployment(version["id"], expected_revision=0,
        endpoint_url=config["external_service"]["endpoint"], auth_env_var=config["external_service"]["auth_env"])
    capacity = ExecutionCapacity(tmp_path / "capacity").start()
    sessions = ExternalSessions(tmp_path / "platform")
    cleanup = ExternalCleanup(sessions, capacity)
    validations = ExternalValidations(tmp_path, registry, sessions, capacity, cleanup)
    wire_calls, close_calls, commit_states = [], [], []
    real_act, real_close, real_record = PolicyClientV2.act_observation, PolicyClientV2.close_episode, registry.record_validation

    def observe_actual_act(client, *args, **kwargs):
        assert registry.model(version["id"], consumer_runtime_identity=IDENTITY)["status"] == "UNVERIFIED"
        result = real_act(client, *args, **kwargs)
        wire_calls.append(result)
        return result

    def observe_actual_close(client, *args, **kwargs):
        result = real_close(client, *args, **kwargs)
        close_calls.append(args)
        return result

    def observe_commit(*args, **kwargs):
        if kwargs["passed"]:
            commit_states.append(registry.model(version["id"], consumer_runtime_identity=IDENTITY)["status"])
            assert len(wire_calls) == len(close_calls) == 2
            assert host.records and all(row["state"] == "CLOSED" for row in host.records.values())
            assert not host.processes
        return real_record(*args, **kwargs)

    monkeypatch.setattr(PolicyClientV2, "act_observation", observe_actual_act)
    monkeypatch.setattr(PolicyClientV2, "close_episode", observe_actual_close)
    monkeypatch.setattr(registry, "record_validation", observe_commit)
    try:
        cleanup.start()
        validations.start()
        assert registry.model(version["id"], consumer_runtime_identity=IDENTITY)["status"] == "UNVERIFIED"
        assert registry.latest_validation(version["id"]) is None
        job = validations.submit(version["id"], deployment["id"], "real-probe-synthetic-wire")
        done = wait_for(lambda: (item if (item := validations.get(job["id"]))["status"]
                                in validations_module.TERMINAL else None), timeout=20)
        assert done["status"] == "PASSED", done.get("error") or done
        assert commit_states == ["UNVERIFIED"]
        report = done["report"]
        assert report["fixture_sha256"] == fixture_sha
        assert report["fixture_metadata_sha256"] == hashlib.sha256(fixture.with_suffix(".json").read_bytes()).hexdigest()
        assert len(report["actual_rpc_episodes"]) == 2
        assert [episode["policy_seed"] for episode in report["actual_rpc_episodes"]] == [42, 43]
        assert len({episode["request_sha256"] for episode in report["actual_rpc_episodes"]}) == 2
        # The explicit adapter resets its counter for each real OpenEpisode RPC.
        assert wire_calls[0].action == wire_calls[1].action
        assert report["session_released"] and not report["native_task_success_evaluated"]
        assert all(done["validation"]["checks"].values())
        ready = registry.model(version["id"], consumer_runtime_identity=IDENTITY)
        assert ready["status"] == "READY" and ready["validation"]["id"] == done["validation"]["id"]
        wait_for(lambda: capacity.snapshot()["active_count"] == 0)
        assert sessions.pending() == [] and not sessions.active and not host.processes
        assert provider.describe_model() == host.descriptor
    finally:
        validations.close()
        sessions.close()
        cleanup.close()
        registry.close()
        capacity.close()


def test_external_ready_artifacts_and_legacy_route_boundaries(tmp_path, monkeypatch):
    """Read-only downloads use registry records; admission evidence here is synthetic."""
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "module-default"))
    monkeypatch.setattr(controls, "consumer_identity", lambda: IDENTITY)
    # Factory routes and model projections share the validation service identity.
    monkeypatch.setattr(validations_module, "consumer_identity", lambda: IDENTITY)
    from local_platform.integration.external_bindings import descriptor_digest
    from local_platform.app.factory import create_app
    app = create_app(tmp_path / "server")
    manager, registry = app.state.manager, app.state.model_registry
    try:
        with authenticated_client(app) as client:
            family = registry.create_family("Synthetic artifact test")
            version = registry.create_version(family["id"], name="Artifact candidate",
                                               descriptor=descriptor(), expected_revision=1)
            deploy = registry.create_deployment(version["id"], endpoint_url="http://127.0.0.1:8100",
                                                auth_env_var="SYNTHETIC_TOKEN", expected_revision=0)
            prefix = f"/api/models/{version['id']}/artifacts/"
            for name in ["manifest.json", "validation.json", "weights.safetensors"]:
                assert client.get(prefix + name).status_code == 404
            validation = registry.record_validation(version["id"], deploy["id"],
                consumer_runtime_identity=IDENTITY, passed=True, checks={"synthetic_artifact_fixture": True})
            for name, expected in [("manifest.json", version["descriptor"]), ("validation.json", validation)]:
                downloaded = client.get(prefix + name)
                assert downloaded.status_code == 200, downloaded.text
                assert downloaded.json() == expected
                assert downloaded.headers["content-type"].startswith("application/json")
                assert downloaded.headers["content-disposition"] == f'attachment; filename="{version["id"]}-{name}"'
            assert descriptor_digest(client.get(prefix + "manifest.json").json()) == version["content_sha256"]
            evidence = client.get(prefix + "validation.json").json()
            assert evidence["report_kind"] == "protocol_io" and evidence["weights_attestation"] == "provider_declared"
            assert evidence["task_success_evaluated"] is False and evidence["quality_evaluated"] is False
            assert client.get(prefix + "weights.safetensors").status_code == 404
            assert client.get(prefix + "other.json").status_code == 404
            assert not (manager.directory / "models" / version["id"]).exists()

            before = client.get("/api/runs").json()["total"]
            rejected = client.post("/api/evaluations", json={"model_id": version["id"], "capture_mode": "none"})
            assert rejected.status_code in {404, 405}
            assert client.get("/api/runs").json()["total"] == before
            assert manager.compute_lock.snapshot()["active_count"] == 0

            for identifier, algorithm, kind in [("supported-legacy", "oft-libero10", "vision_language_action"),
                    ("unsupported-legacy", "unknown-policy", "vision_language_action"),
                    ("internal-baseline", "linear-tanh-v1", "continuous_control_baseline")]:
                manager.models.legacy._save("models", {"id": identifier, "algorithm": algorithm,
                    "model_kind": kind, "status": "UNVERIFIED"})
            visible = {item["id"] for item in client.get("/api/models").json()["items"]}
            assert visible == {version["id"], "supported-legacy"}
            assert {item["id"] for item in manager.models.legacy.list()} == {
                "supported-legacy", "unsupported-legacy", "internal-baseline"}

            # A new deployment invalidates downloads until its own IO check passes.
            registry.create_deployment(version["id"], endpoint_url="http://127.0.0.1:8101", expected_revision=1)
            assert client.get(prefix + "manifest.json").status_code == 404
            assert client.get(prefix + "validation.json").status_code == 404
    finally:
        manager.store.db.close()
        manager.models.legacy.db.close()
