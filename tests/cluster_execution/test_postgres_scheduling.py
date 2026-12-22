"""Real SQL transactions across two control sessions; Kubernetes responses are simulated."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from local_platform.cluster_execution.kubernetes import KubernetesError, KubernetesTransportUnavailable
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution.sealed_result import sealed_probe_result
from tests.cluster_execution import test_postgres_tasks as tasks
from tests.cluster_execution.test_postgres_tasks import create, running, worker_finished

base_rig = cluster.rig
controllers = tasks.controllers


def retry(controller, task, key):
    return controller.api.post(
        task["status_url"] + "/retry", headers={"Idempotency-Key": key}, json={"expected_revision": task["revision"]}
    )


def test_storage_pause_fences_new_retries_but_preserves_receipt_replays(controllers, postgres_credentials):
    from uuid import uuid4
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    first, second = controllers
    volume = uuid4()
    submitted = create(first, "storage-fence").json()
    terminal = tasks.cancel(first, submitted, "stop").json()
    assert terminal["status"] == "CANCELLED"

    with connect(credential) as db:
        def snapshot():
            return (
                db.execute("SELECT status,revision FROM tasks").fetchall(),
                db.execute("SELECT category,queued FROM queue_limits ORDER BY category,name").fetchall(),
                db.execute("SELECT count(*) FROM task_events").fetchone(),
                db.execute("SELECT count(*) FROM submissions").fetchone(),
                db.execute("SELECT count(*) FROM outbox").fetchone(),
            )

        db.execute("""INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds)
                      VALUES(%s,100,200,120)""", (volume,))
        before = snapshot()
        for sample in ((volume, 99), (uuid4(), 500), (volume, 500)):
            db.execute("SELECT report_workstation_storage(%s,%s)", sample)
            if sample == (volume, 500):
                db.execute("UPDATE workstation_storage_guard SET observed_at=clock_timestamp()-interval '121 seconds'")
            refused = retry(second, terminal, "try-again")
            assert refused.status_code == 503 and refused.json()["detail"] == "STORAGE_ADMISSION_PAUSED"
            assert snapshot() == before

        db.execute("SELECT report_workstation_storage(%s,100)", (volume,))
        accepted = retry(first, terminal, "try-again")
        assert accepted.status_code == 202 and accepted.json()["status"] == "QUEUED"
        after = snapshot()
        assert after[0] == [("QUEUED", terminal["revision"] + 1)]
        assert [count for _, count in after[1]] == [1, 1]
        db.execute("SELECT report_workstation_storage(%s,0)", (volume,))
        assert retry(second, terminal, "try-again").json() == accepted.json()
        assert snapshot() == after
        assert tasks.cancel(second, accepted.json(), "stop-again").json()["status"] == "CANCELLED"


def test_retry_after_startup_expiry_is_single_and_increments_fence(controllers):
    first, second = controllers
    task = create(first, "never-issued").json()
    old = first.store.prepare_queued(first.config.namespace)
    db = first.store.db
    assert db.execute("SELECT operation,state FROM execution_intents").fetchone() == {
        "operation": "CREATE_JOB",
        "state": "PENDING",
    }
    db.execute("UPDATE tasks SET startup_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],))
    second.store.enforce_deadlines()
    expired = first.api.get(task["status_url"]).json()
    assert (expired["status"], expired["stop_reason"]) == ("EXPIRED", "STARTUP_DEADLINE")
    assert not first.kube.objects["jobs"] and expired["attempts"][0]["cleanup_complete"]
    assert dict(
        (row["operation"], row["state"]) for row in db.execute("SELECT operation,state FROM execution_intents")
    ) == {"CREATE_JOB": "RETIRED", "STOP_ATTEMPT": "DONE", "GC_OBJECTS": "DONE"}
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda c: retry(c, expired, "recover"), controllers))
    assert [r.status_code for r in responses] == [202, 202] and responses[0].json() == responses[1].json()
    second.service.reconcile_once()
    actual = first.api.get(task["status_url"]).json()
    assert [a["attempt_no"] for a in actual["attempts"]] == [1, 2]
    assert actual["attempts"][1]["fencing_token"] > old["fencing_token"]
    assert retry(second, expired, "recover").json() == responses[0].json()
    assert retry(first, actual, "recover").json()["detail"] == "IDEMPOTENCY_CONFLICT"
    assert retry(first, actual, "restart-again").status_code == 409
    assert len(first.kube.objects["jobs"]) == 1


def test_startup_expiry_releases_capacity_after_partial_input_creation(controllers, monkeypatch):
    first, second = controllers
    db = first.store.db
    db.execute("UPDATE execution_pools SET active_capacity=1 WHERE id='cpu'")
    task = create(first, "partial-inputs").json()
    key = first.store.prepare_queued(first.config.namespace)["attempt_id"]
    next_task = create(second, "after-partial").json()

    def reject_config(_):
        raise KubernetesError("POST", "configmaps", 403)

    monkeypatch.setattr(first.executor.client, "create_config_map", reject_config)
    with pytest.raises(KubernetesError, match="403"):
        first.executor.dispatch_attempt(key)
    assert first.store.get(key)["submitted_at"] is None
    assert db.execute("SELECT state FROM execution_intents").fetchone()[0] == "PENDING"
    assert second.store.prepare_queued(first.config.namespace) is None
    db.execute("UPDATE tasks SET startup_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],))
    second.store.enforce_deadlines()
    expired = first.api.get(task["status_url"]).json()
    assert (expired["status"], expired["stop_reason"]) == ("EXPIRED", "STARTUP_DEADLINE")
    attempt = first.store.get(key)
    assert attempt["cleanup_complete"] and not attempt["objects_cleaned"]
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == next_task["id"]
    assert second.executor.reconcile(key)["objects_cleaned"]
    secret, = first.kube.objects["secrets"].values()
    assert secret["metadata"]["deletionTimestamp"]
    assert not first.kube.objects["jobs"] and not first.kube.objects["configmaps"]
    assert {(row["operation"], row["state"], row["target_uid"]) for row in db.execute(
        "SELECT operation,state,target_uid FROM execution_intents WHERE attempt_id=%s", (key,)
    )} == {("CREATE_JOB", "RETIRED", None), ("GC_OBJECTS", "DONE", None), ("STOP_ATTEMPT", "DONE", None),
           ("DELETE_OBJECT", "DONE", secret["metadata"]["uid"])}


@pytest.mark.parametrize("kind", ["Secret", "ConfigMap"])
def test_cancel_releases_slot_but_late_object_keeps_collection_open(controllers, monkeypatch, kind):
    first, second = controllers
    db = second.store.db
    db.execute("UPDATE execution_pools SET active_capacity=1 WHERE id='cpu'")
    task = create(first, "late-write").json()
    key = first.store.prepare_queued(first.config.namespace)["attempt_id"]
    next_task = create(second, "next-task").json()
    pending = []
    method = "create_secret" if kind == "Secret" else "create_config_map"
    post = getattr(first.executor.client, method)

    def lost(manifest):
        assert first.store.db.info.transaction_status.name == "IDLE"
        assert db.execute("SELECT pending_input FROM remote_attempts WHERE attempt_id=%s", (key,)).fetchone()[0] == kind
        pending.append(manifest)
        raise KubernetesTransportUnavailable("POST outcome unknown")

    monkeypatch.setattr(first.executor.client, method, lost)
    with pytest.raises(KubernetesTransportUnavailable):
        first.executor.dispatch_attempt(key)
    assert second.executor.cancel(key)["cleanup_complete"]
    assert first.api.get(task["status_url"]).json()["status"] == "CANCELLED"
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == next_task["id"]
    for actor in (second, first):
        attempt = actor.executor.reconcile(key)
        assert not attempt["objects_cleaned"] and kind in attempt["pending_reason"]
        assert db.execute("SELECT state FROM execution_intents WHERE attempt_id=%s AND operation='GC_OBJECTS'",
                          (key,)).fetchone()[0] == "PENDING"
    original = post(pending[0])
    assert second.executor.reconcile(key)["objects_cleaned"]
    assert db.execute("SELECT pending_input FROM remote_attempts WHERE attempt_id=%s", (key,)).fetchone()[0] is None
    assert db.execute("SELECT state FROM execution_intents WHERE attempt_id=%s AND operation='GC_OBJECTS'",
                      (key,)).fetchone()[0] == "DONE"
    assert db.execute("SELECT target_uid FROM execution_intents WHERE attempt_id=%s AND operation='DELETE_OBJECT'"
                      " AND target_kind=%s", (key, kind)).fetchone()[0] == original["metadata"]["uid"]
    assert not first.kube.objects["jobs"]


@pytest.mark.parametrize("stop", ["cancel", "requested", "expired"])
def test_two_controllers_recheck_submission_after_input_write(controllers, monkeypatch, stop):
    first, second = controllers
    task = create(first, "while-preparing").json()
    key = first.store.prepare_queued(first.config.namespace)["attempt_id"]
    create_config = first.executor.client.create_config_map
    db = second.store.db

    def stop_before_reply(manifest):
        assert first.store.db.info.transaction_status.name == "IDLE"
        if stop == "expired":
            db.execute("UPDATE tasks SET startup_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s",
                       (task["id"],))
        elif stop == "requested":
            current = second.api.get(task["status_url"]).json()
            second.store.request_cancel(task["id"], project="default", actor="team", key="request",
                                        expected_revision=current["revision"], orchestrated_stop=True)
            assert second.store.pending_stops() == [key]
        else:
            assert second.executor.cancel(key)["cleanup_complete"]
            assert not second.executor.reconcile(key)["objects_cleaned"]
            assert not any(req.method == "DELETE" for req in first.kube.calls)
        return create_config(manifest)

    monkeypatch.setattr(first.executor.client, "create_config_map", stop_before_reply)
    with pytest.raises(AttemptFenced, match="STARTUP_DEADLINE" if stop == "expired" else "no longer authorizes"):
        first.executor.dispatch_attempt(key)
    if stop == "expired":
        second.store.enforce_deadlines()
    elif stop == "requested":
        second.executor.cancel(key)
    assert not first.kube.objects["jobs"] and first.store.get(key)["submitted_at"] is None
    assert second.executor.reconcile(key)["objects_cleaned"]
    for kind in ("secrets", "configmaps"):
        document, = first.kube.objects[kind].values()
        assert document["metadata"]["deletionTimestamp"]
    current = second.api.get(task["status_url"]).json()
    assert current["status"] == ("EXPIRED" if stop == "expired" else "CANCELLED")
    assert retry(second, current, "try-again").status_code == 202
    second.service.reconcile_once()
    assert len(first.kube.objects["jobs"]) == 1


def test_lost_job_reply_stays_reserved_after_input_retry_and_expiry(controllers, monkeypatch):
    first, second = controllers
    db = second.store.db
    db.execute("UPDATE execution_pools SET active_capacity=1 WHERE id='cpu'")
    task = create(first, "job-uncertain").json()
    key = first.store.prepare_queued(first.config.namespace)["attempt_id"]
    create(second, "after-uncertain")
    create_job = first.executor.client.create_job

    def lost(manifest):
        create_job(manifest)
        raise KubernetesTransportUnavailable("lost JOB")

    def read_failed(_):
        raise KubernetesTransportUnavailable("input unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(first.executor.client, "create_job", lost)
        patch.setattr(first.executor.client, "get_job", lambda _: None)
        with pytest.raises(KubernetesTransportUnavailable, match="lost JOB"):
            first.executor.dispatch_attempt(key)
    submitted = first.store.get(key)["submitted_at"]
    assert submitted
    with monkeypatch.context() as patch:
        patch.setattr(second.executor.client, "get_job", lambda _: None)
        patch.setattr(second.executor.client, "get_config_map", read_failed)
        with pytest.raises(KubernetesTransportUnavailable, match="input unavailable"):
            second.executor.dispatch_attempt(key)
        db.execute("UPDATE tasks SET startup_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],))
        second.store.enforce_deadlines()
        held = second.executor.reconcile(key)
        assert held["submitted_at"] == submitted and not held["cleanup_complete"]
        assert second.store.prepare_queued(first.config.namespace) is None
        assert db.execute("SELECT state FROM execution_intents WHERE operation='CREATE_JOB'").fetchone()[0] == "UNKNOWN"
        assert not any(req.method == "DELETE" for req in first.kube.calls)
    job, = first.kube.objects["jobs"].values()
    assert second.executor.cancel(key)["job_uid"] == job["metadata"]["uid"]
    assert job["metadata"]["deletionTimestamp"]
    assert not first.store.get(key)["cleanup_complete"]


def test_lost_create_and_restarted_controller_preserve_obligation(controllers, monkeypatch):
    first, second = controllers
    task = create(first, "uncertain").json()
    attempt = first.store.prepare_queued(first.config.namespace)
    client = first.executor.client
    original = client.create_job

    def lost(manifest):
        original(manifest)
        raise KubernetesTransportUnavailable("CREATE delivery unknown")

    with monkeypatch.context() as overrides:
        overrides.setattr(client, "create_job", lost)
        overrides.setattr(client, "get_job", lambda _: None)
        with pytest.raises(KubernetesTransportUnavailable):
            first.executor.dispatch_attempt(attempt["attempt_id"])
    db = second.store.db
    assert db.execute("SELECT state FROM execution_intents").fetchone()[0] == "UNKNOWN"
    second.service.reconcile_once()
    state = first.api.get(task["status_url"]).json()["attempts"]
    assert len(state) == len(first.kube.objects["jobs"]) == 1 and state[0]["attempt_id"] == attempt["attempt_id"]
    assert db.execute("SELECT target_uid,state FROM execution_intents").fetchone() == {
        "target_uid": state[0]["job_uid"],
        "state": "DONE",
    }


def test_running_deadline_holds_capacity_until_confirmed_and_fences_old_worker(controllers):
    first, second = controllers
    db = first.store.db
    db.execute("UPDATE execution_pools SET active_capacity=1 WHERE id='cpu'")
    task, attempt, auth, pod = running(controllers)
    other = create(first, "other").json()
    assert second.store.prepare_queued(first.config.namespace) is None
    db.execute("UPDATE tasks SET run_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],))
    with pytest.raises(AttemptFenced, match="RUN_DEADLINE"):
        second.executor.heartbeat(attempt["attempt_id"], **auth)
    second.store.enforce_deadlines()
    stopping = first.api.get(task["status_url"]).json()
    assert stopping["status"] == "CANCELLING" and stopping["stop_reason"] == "RUN_DEADLINE"
    assert not stopping["attempts"][0]["cleanup_complete"] and retry(first, stopping, "too-early").status_code == 409
    assert second.store.prepare_queued(first.config.namespace) is None
    with pytest.raises(AttemptFenced):
        first.executor.publish(attempt["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth)
    db.execute(
        "UPDATE execution_intents SET created_at=clock_timestamp()-interval '2 hours' WHERE operation='STOP_ATTEMPT'"
    )
    second.store.enforce_deadlines()
    uncertain = first.api.get(task["status_url"]).json()
    assert uncertain["status"] == "RECOVERY_REQUIRED" and uncertain["stop_reason"] == "RUN_DEADLINE"
    assert not uncertain["attempts"][0]["cleanup_complete"] and retry(first, uncertain, "unproven").status_code == 409
    worker_finished(first, attempt, pod)
    second.executor.reconcile(attempt["attempt_id"])
    assert first.api.get(task["status_url"]).json()["status"] == "EXPIRED"
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == other["id"]
    assert (
        db.execute(
            "SELECT count(*) FROM execution_intents WHERE operation='DELETE_OBJECT' AND target_uid IS NULL"
        ).fetchone()[0]
        == 0
    )


def test_overdue_worker_exit_keeps_finished_receipt_and_requires_proof(controllers):
    first, second = controllers
    task, attempt, auth, pod = running(controllers)
    receipt = sealed_probe_result(first.config, attempt)
    candidate = first.executor.publish(attempt["attempt_id"], result=receipt, **auth)["candidate_receipt"]
    db = second.store.db
    assert candidate["exit_deadline_at"] and db.execute("SELECT state FROM worker_leases").fetchone()[0] == "FINISHED"
    db.execute("UPDATE result_candidates SET exit_deadline_at=clock_timestamp()-interval '1 second'")
    second.service.reconcile_once()
    stalled = first.api.get(task["status_url"]).json()
    assert (
        stalled["status"] == "RECOVERY_REQUIRED"
        and stalled["desired_state"] == "RUN"
        and stalled["stop_reason"] == "STOP_AFTER_COMPLETE"
    )
    assert not stalled["attempts"][0]["cleanup_complete"] and not db.execute("SELECT 1 FROM publications").fetchone()
    assert first.kube.objects["jobs"][attempt["job_name"]]["metadata"]["deletionTimestamp"]
    assert retry(second, stalled, "early").status_code == 409
    worker_finished(first, attempt, pod)
    first.kube.objects["jobs"][attempt["job_name"]]["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    second.executor.reconcile(attempt["attempt_id"])
    handle = RemoteHandle(RemoteWorkerRunner(first.service), attempt, None)
    assert handle.wait(timeout=0).json("result.json") == {"answer": 42}
    assert first.api.get(task["status_url"]).json()["status"] == "SUCCEEDED"
    assert (
        retry(second, first.api.get(task["status_url"]).json(), "no-overwrite").json()["detail"]
        == "RESULT_ALREADY_COMMITTED"
    )
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1


def test_dispatch_claims_a_bounded_batch_without_waiting_for_another_tick(controllers, monkeypatch):
    from local_platform.cluster_execution import service

    first, second = controllers
    monkeypatch.setattr(service, "MAX_CLAIMS_PER_PASS", 3, raising=False)
    with first.store.unit_of_work():
        first.store.db.execute("UPDATE execution_pools SET active_capacity=4 WHERE id='cpu'")
    rows = [create(first, f"batch-{i}").json() for i in range(4)]
    assert second.service.reconcile_once(attempt_ids=set())
    initial = [first.api.get(row["status_url"]).json() for row in rows]
    assert [len(task["attempts"]) for task in initial] == [1, 1, 1, 0]
    assert all(task["status"] == "STARTING" for task in initial[:3])
    assert initial[-1]["status"] == "QUEUED" and len(first.kube.objects["jobs"]) == 3
    assert second.service.reconcile_once(attempt_ids=set())
    detail = [first.api.get(row["status_url"]).json() for row in rows]
    assert all(len(task["attempts"]) == 1 for task in detail)
    assert len(first.kube.objects["jobs"]) == 4


def test_gpu_sizing_skips_unserved_frozen_profiles_without_losing_their_queue_position(controllers):
    first, second = controllers
    store = first.store
    base = first.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=first.profile.id)
    # Queue policy only. These synthetic v1 requests never reach a Kubernetes Job.
    gpu = {**base, "requirements": {**base["requirements"], "gpu_memory_mib": 2048}}
    old, current = "b" * 64, "f" * 64
    update = "UPDATE execution_pools SET active_capacity=2,gpu_profile_digests=%s WHERE id='gpu'"
    store.db.execute(update, ([current],))
    with store.unit_of_work() as work:
        blocked = work.tasks.accept("default", "team", "old", "test", "old", {**gpu, "profile_sha256": old})
        fresh = work.tasks.accept("default", "team", "new", "test", "new", {**gpu, "profile_sha256": current})
    assert store.task_detail(blocked["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == fresh["id"]
    assert not store.prepare_queued(first.config.namespace)
    assert store.db.execute("SELECT count(*) FROM execution_intents").fetchone()[0] == 1
    store.db.execute(update, ([old, current],))
    assert "dispatch_blocker" not in store.task_detail(blocked["id"], project="default")
    assert store.prepare_queued(first.config.namespace)["task_id"] == blocked["id"]


def test_weighted_projects_and_independent_active_pools(controllers):
    first, second = controllers
    store = first.store
    db = store.db
    db.execute(
        "INSERT INTO queue_limits(category,name,capacity,queue_wait_seconds,weight) VALUES('project','other',12,1000,2)"
    )
    db.execute("UPDATE execution_pools SET active_capacity=0 WHERE id='gpu'")
    cpu = first.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=first.profile.id)
    # Freeze a distinct GPU requirement for queue policy. No claim of a hardware execution is made.
    gpu = {**cpu, "requirements": {**cpu["requirements"], "gpu_memory_mib": 2048}}
    with store.unit_of_work() as w:
        w.tasks.accept("default", "team", "gpu", "test", "gpu", gpu)
        for i in range(6):
            for project in ("default", "other"):
                w.tasks.accept(project, "team", str(i), "test", "same-" + str(i), cpu)
    for i in range(6):
        assert second.store.prepare_queued(first.config.namespace)
    by_project = {
        r["project_id"]: r["n"]
        for r in db.execute("SELECT project_id,count(*) AS n FROM tasks WHERE status='STARTING' GROUP BY project_id")
    }
    assert by_project == {"default": 2, "other": 4}
    assert db.execute("SELECT status FROM tasks WHERE source_id='gpu'").fetchone()[0] == "QUEUED"
    assert len({a["run_id"] for a in store.list()}) == 6


def test_deadline_and_independent_claim_survive_queue_maintenance_failure(controllers, monkeypatch, caplog):
    from local_platform.persistence.business_queue import BusinessQueue

    first, second = controllers
    expired = create(first, "expired").json()
    ready = create(first, "ready").json()
    first.store.db.execute(
        "UPDATE tasks SET queue_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s",
        (expired["id"],),
    )

    def unavailable(self, *, reconcile_counts):
        raise RuntimeError("maintenance unavailable")

    monkeypatch.setattr(BusinessQueue, "maintain", unavailable)
    assert not second.service.reconcile_once()
    assert "Business queue maintenance failed" in caplog.text
    assert first.api.get(expired["status_url"]).json()["status"] == "EXPIRED"
    assert first.api.get(ready["status_url"]).json()["current_attempt_id"]


def test_capacity_race_and_queue_expiry_while_pool_is_full(controllers):
    first, second = controllers
    db = first.store.db
    db.execute("UPDATE execution_pools SET active_capacity=1 WHERE id='cpu'")
    for name in ("a", "b", "c"):
        assert create(first, name).status_code == 202
    prepared = tasks.concurrent([lambda c=c: c.store.prepare_queued(c.config.namespace) for c in controllers])
    assert sum(row is not None for row in prepared) == 1
    db.execute("UPDATE tasks SET queue_deadline_at=clock_timestamp()-interval '1 second' WHERE status='QUEUED'")
    second.store.enforce_deadlines()
    assert db.execute("SELECT count(*) FROM tasks WHERE status='EXPIRED'").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM execution_intents").fetchone()[0] == 1
    assert db.execute("SELECT sum(queued) FROM queue_limits").fetchone()[0] == 0


def test_finalize_deadline_keeps_candidate_and_blocks_tampered_publication(controllers):
    first, second = controllers
    task, attempt, auth, pod = running(controllers)
    output = sealed_probe_result(first.config, attempt)
    first.executor.publish(attempt["attempt_id"], result=output, **auth)
    db = second.store.db
    db.execute("UPDATE tasks SET finalize_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],))
    second.store.enforce_deadlines()
    state = first.api.get(task["status_url"]).json()
    assert (state["status"], state["stop_reason"]) == ("RECOVERY_REQUIRED", "FINALIZE_DEADLINE")
    from local_platform.app.public_dispatch import PublicDispatch
    public = PublicDispatch(first.store, first.config)
    with pytest.raises(TimeoutError):
        public.wait(attempt["attempt_id"], timeout=0)
    assert db.execute("SELECT count(*) FROM result_candidates").fetchone()[0] == 1
    worker_finished(first, attempt, pod)
    second.executor.reconcile(attempt["attempt_id"])
    handle = RemoteHandle(RemoteWorkerRunner(first.service), attempt, None)
    from pathlib import Path

    file = next(Path(first.config.controller_output_root).rglob("result.json"))
    original = file.read_bytes()
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="identity|changed|differ|match"):
        handle.wait(timeout=0)
    assert not db.execute("SELECT 1 FROM publications").fetchone() and file.exists()
    file.write_bytes(original)
    assert handle.wait(timeout=0).json("result.json") == {"answer": 42}
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
