from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import time

from fastapi import HTTPException
import pytest

from local_platform.native.evaluation_warmup import NativeActionGate, WorkerWarmup
from local_platform.cluster_execution.ledger import evaluation_warmup as ledger
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution import test_postgres_tasks as tasks

base_rig = cluster.rig
controllers = tasks.controllers


def test_simulator_waits_and_reports_only_after_step(tmp_path):
    envelope = {"run_id": "r1", "attempt_id": "a1", "fencing_token": 3,
                "payload": {"invocation": {"warmup": {"idle_seconds": 3}}}}
    worker = WorkerWarmup(envelope, "pod1", tmp_path / "ipc")
    gate = NativeActionGate(worker.directory)
    with ThreadPoolExecutor() as executor:
        task = executor.submit(gate.before_inference)
        deadline = time.monotonic() + 2
        while "ready" not in worker.evidence():
            assert time.monotonic() < deadline
            time.sleep(.01)
        with pytest.raises(ValueError):
            worker.grant({**worker.identity, "pod_uid": "stale"})
        assert not task.done()
        gate.after_step([0.] * 7)
        assert "first" not in worker.evidence()
        worker.grant(worker.identity)
        task.result(timeout=1)
        assert "first" not in worker.evidence()
        gate.after_step([1.] * 7)
        first = worker.evidence()["first"]
        gate.before_inference()
        gate.after_step([2.] * 7)
        assert first == worker.evidence()["first"] and first["width"] == 7


@pytest.fixture
def native_attempt(controllers, monkeypatch):
    # Real scheduler, Pod grant, PostgreSQL and two independent controllers. The simulated
    # CPU worker has no checkpoint. Substitute only the immutable warmup invocation marker.
    source = "warm-test"
    first, other = controllers
    accepted = first.api.post("/api/v2/tasks", headers={"Idempotency-Key": source},
                              json={"scope": "native", "run_id": source, "handler": "cpu.probe", "payload": {}})
    assert accepted.status_code == 202, accepted.text
    task = accepted.json()
    other.service.reconcile_once()
    attempt_id = first.api.get(task["status_url"]).json()["current_attempt_id"]
    cluster.start(other, first.store.get(attempt_id))
    for ctrl in controllers:
        original = ctrl.store.get
        def prepared(aid, original=original):
            attempt = original(aid)
            attempt["envelope"]["payload"]["invocation"] = {"warmup": {"idle_seconds": 90}}
            return attempt
        monkeypatch.setattr(ctrl.store, "get", prepared)
    def report(evidence):
        with first.store.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            return ledger.heartbeat(work, task, first.store.get(attempt_id), evidence, 90)
    return source, controllers, report


def test_only_ready_current_lease_can_submit_and_duplicate_click_is_idempotent(native_attempt):
    source, (first, second), report = native_attempt
    click_ms = time.time() * 1000
    timing = {"click_ms": click_ms, "selection_to_click_ms": 90000.0, "clock_error_ms": 3.2}
    def submit(store):
        return ledger.member_status(store, source, 90, submit=True, browser_timing=timing)
    with pytest.raises(HTTPException):
        submit(second.store)
    assert report({"ready": True}) == {}
    ready = ledger.member_status(second.store, source, 90)
    assert ready["stage"] == "ready"
    assert report({"ready": True}) == {}
    assert ledger.member_status(first.store, source, 90)["expires_at"] == ready["expires_at"]
    with ThreadPoolExecutor() as pool:
        clicks = list(pool.map(submit, (first.store, second.store)))
    assert clicks[0]["submitted_at"] == clicks[1]["submitted_at"]
    assert report({})["warmup_activation"]["pod_uid"] == ready["pod_uid"]
    first_action = {"width": 7, "applied_ns": time.time_ns(), "action_sha256": "a" * 64}
    report({"first": first_action})
    assert ledger.member_status(second.store, source, 90)["first_action"]["applied_ns"] == first_action["applied_ns"]
    history = ledger.recorded_timing(second.store, source)
    assert history["selection_to_action_ms"] - history["click_to_action_ms"] == pytest.approx(90000)
    assert history["clock_error_ms"] == 3.2


def test_ready_session_waits_for_lease_renewal_without_extending_idle_timeout(native_attempt):
    source, (first, other), report = native_attempt
    report({"ready": True})
    ready = ledger.member_status(first.store, source, 90)
    attempt = first.store.get(ready["attempt_id"])
    with first.store.unit_of_work() as work:
        previous = work.tasks.db.execute(
            "UPDATE worker_leases SET expires_at=clock_timestamp()+interval '1 second' WHERE attempt_id=%s "
            "RETURNING expires_at,token_hash", (attempt["attempt_id"],)).fetchone()
    # The worker renews before expiry. Another reader still sees the old
    # committed lease during the interval before the renewal commits.
    with first.store.unit_of_work() as work:
        work.leases.renew(attempt, previous["token_hash"], seconds=30)
        work.tasks.db.execute("SELECT pg_sleep(greatest(0,extract(epoch FROM %s::timestamptz-clock_timestamp())))",
                              (previous["expires_at"],)).fetchone()
        waiting = ledger.member_status(other.store, source, 90)
        assert waiting["stage"] == "waiting_for_lease" and waiting["expires_at"] == ready["expires_at"]
        with pytest.raises(HTTPException) as blocked:
            ledger.member_status(other.store, source, 90, submit=True)
        assert blocked.value.status_code == 409
    assert ledger.member_status(other.store, source, 90)["stage"] == "ready"
    assert ledger.member_status(other.store, source, 90, submit=True)["stage"] == "submitted"


def test_idle_expiry_without_any_browser_poll_revokes_prepared_attempt(native_attempt):
    source, (first, other), report = native_attempt
    report({"ready": True})
    with first.store.unit_of_work():
        first.store.db.execute("""UPDATE submissions SET created_at=clock_timestamp()-interval '91 seconds'
                              WHERE actor_id='native-warmup' AND operation=%s""", (ledger.READY,))
    assert ledger.member_status(other.store, source, 90)["stage"] == "expired"
    assert report({"ready": True}) == {"cancel_requested": True}
    with pytest.raises(HTTPException):
        ledger.member_status(other.store, source, 90, submit=True)
    assert ledger.member_status(first.store, source, 90)["stage"] == "expired"


def test_picker_advertises_only_current_ready_warm_profiles():
    from local_platform.native.execution_service import NativeExecutionService
    profile = SimpleNamespace(id="candidate", image="current-image", sha256="profile-hash")
    cfg = SimpleNamespace(profiles={profile.id: profile}, evaluation_warmup_seconds={profile.id: 90})
    records = [{"id": key, "status": "READY", "cluster_profile_id": profile.id,
                "cluster_profile_sha256": profile.sha256, "cluster_image_digest": image}
               for key, image in (("eligible", profile.image), ("former", "old-image"))]
    service = SimpleNamespace(source="libero_native",
                              models=lambda: [{"id": row["id"], "status": "READY"} for row in records],
                              manager=SimpleNamespace(models=SimpleNamespace(list=lambda: records),
                                  cluster_execution=SimpleNamespace(executor=SimpleNamespace(configuration=cfg))))
    current, older = NativeExecutionService.option_models(service)
    assert current["warmup_idle_seconds"] == 90
    assert "warmup_idle_seconds" not in older
