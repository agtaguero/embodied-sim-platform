"""Two HTTP controllers share one real PostgreSQL database and a simulated Kubernetes API."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from types import SimpleNamespace
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from local_platform.cluster_execution import ClusterExecutor, KubernetesClient
from local_platform.cluster_execution.api import mount_cluster_execution_api
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.cluster_execution.service import ClusterService
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution.sealed_result import sealed_probe_result

base_rig = cluster.rig


@pytest.fixture
def controllers(postgres_credentials, base_rig, tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    config = replace(
        base_rig.config, controller_input_root=str(inputs), controller_output_root=str(tmp_path / "outputs")
    )

    def new_client(settings):
        return KubernetesClient(
            "https://kube.example", settings.namespace, client=httpx.Client(transport=base_rig.kube.transport)
        )

    monkeypatch.setattr(KubernetesClient, "from_configuration", staticmethod(new_client))
    with ExitStack() as stack:
        result = []
        for _ in range(2):
            executor = stack.enter_context(closing(ClusterExecutor.from_configuration(tmp_path, config)))
            service = ClusterService(executor)
            app = FastAPI()
            mount_cluster_execution_api(app, service)
            result.append(
                SimpleNamespace(
                    api=stack.enter_context(TestClient(app)),
                    executor=executor,
                    store=executor.store,
                    service=service,
                    config=config,
                    kube=base_rig.kube,
                    profile=base_rig.profile,
                )
            )
        yield result


def create(controller, source, key=None):
    return controller.api.post(
        "/api/v2/tasks",
        headers={"Idempotency-Key": key or source},
        json={"scope": "test", "run_id": source, "handler": "cpu.probe", "payload": {}},
    )


def cancel(controller, task, key):
    return controller.api.post(
        task["status_url"] + "/cancel",
        json={"expected_revision": task["revision"]},
        headers={"Idempotency-Key": key},
    )


def concurrent(operations):
    gate = threading.Barrier(len(operations))

    def run(operation):
        gate.wait(timeout=10)
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        return list(pool.map(run, operations))


def test_enrolled_disk_controls_admission_dispatch_and_replay(controllers, postgres_credentials):
    from uuid import uuid4
    from local_platform.persistence.business_queue import BusinessQueue
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    first, second = controllers
    volume = uuid4()
    with connect(credential) as admin:
        existing = create(first, 'before-enrollment').json()
        owner = str(uuid4())
        business = BusinessQueue(second.store)
        admin.execute("""INSERT INTO business_work(project_id,lane,source_id,round,state,queue_deadline_at,charged)
                         VALUES ('default','generation','already-queued',1,'QUEUED',clock_timestamp()+interval '1 hour',false)""")
        admin.execute('INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds) VALUES(%s,100,200,30)', (volume,))
        for sample in ((None, None), (uuid4(), 500), (volume, 99)):
            admin.execute('SELECT report_workstation_storage(%s,%s)', sample)
            refused = create(second, 'await-storage')
            assert refused.status_code == 503 and refused.json()['detail'] == 'STORAGE_ADMISSION_PAUSED'
            assert create(second, 'before-enrollment').json() == existing
            assert second.store.prepare_queued('tests') is None
            assert business.claim('generation', owner, source='already-queued') is None
            assert admin.execute('SELECT count(*) FROM tasks').fetchone() == (1,)
            assert admin.execute('SELECT count(*) FROM remote_runs').fetchone() == (1,)
        cancelled = cancel(first, existing, 'cancel-during-low-storage')
        assert cancelled.status_code == 202 and cancelled.json()['status'] == 'CANCELLED'
        admin.execute('SELECT report_workstation_storage(%s,150)', (volume,))
        assert business.claim('generation', owner, source='already-queued')['state'] == 'DISPATCHED'
        assert create(first, 'await-storage').status_code == 202
        admin.execute("UPDATE workstation_storage_guard SET observed_at=clock_timestamp()-interval '31 seconds'")
        assert second.store.prepare_queued('tests') is None
        admin.execute('SELECT report_workstation_storage(%s,500)', (volume,))
        assert second.store.prepare_queued('tests')['run_id'] == 'await-storage'


def test_public_idempotency_capacity_revision_and_restart(controllers):
    first, second = controllers
    first.store.db.execute("UPDATE queue_limits SET capacity=2")
    a, b = concurrent([lambda: create(first, "one", "key"), lambda: create(second, "one", "key")])
    assert a.status_code == b.status_code == 202 and a.json() == b.json()
    task = a.json()
    assert task["task_id"] == task["id"] and task["status"] == "QUEUED"
    assert second.api.get(task["status_url"]).json()["attempts"] == []
    assert create(second, "different", "key").status_code == 409
    candidates = concurrent([lambda i=i: create(controllers[i % 2], f"next-{i}") for i in range(8)])
    assert sorted(r.status_code for r in candidates) == [202] + [429] * 7
    assert all(r.json()["detail"] == "QUEUE_FULL" for r in candidates if r.status_code == 429)
    with first.store.unit_of_work():
        assert [r[0] for r in first.store.db.execute("SELECT queued FROM queue_limits")] == [2, 2]
        for table in ("tasks", "submissions", "task_events", "outbox"):
            assert first.store.db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 2
        assert first.store.db.execute("SELECT count(*) FROM remote_attempts").fetchone()[0] == 0
    stale = cancel(second, {**task, "revision": task["revision"] + 2}, "stale")
    assert stale.status_code == 409 and stale.json()["detail"] == "REVISION_CONFLICT"
    commands = concurrent([lambda: cancel(first, task, "a"), lambda: cancel(second, task, "b")])
    assert sorted(r.status_code for r in commands) == [202, 409]
    winner = next(i for i, r in enumerate(commands) if r.status_code == 202)
    assert commands[winner].json()["status"] == "CANCELLED"
    assert cancel(second, task, ("a", "b")[winner]).json() == commands[winner].json()
    assert create(second, "after-free").status_code == 202
    assert not first.kube.objects["jobs"]


def test_cancel_prepared_attempt_returns_the_committed_revision(controllers):
    first, second = controllers
    task = create(first, "prepared-cancel").json()
    attempt = first.store.prepare_queued(first.config.namespace)
    assert attempt["state"] == "prepared" and not first.kube.objects["jobs"]
    before = second.api.get(task["status_url"]).json()

    response = cancel(first, before, "original")
    assert response.status_code == 202
    receipt = response.json()
    after = second.api.get(task["status_url"]).json()
    assert receipt["status"] == after["status"] == "CANCELLED"
    assert receipt["revision"] == after["revision"]
    assert cancel(second, before, "original").json() == receipt
    assert cancel(second, receipt, "new").json() == receipt


def test_task_detail_keeps_one_read_snapshot_during_reclamation(controllers, monkeypatch):
    from local_platform.cluster_execution.ledger.task_repository import TaskRepository

    first, second = controllers
    task = create(first, "task-detail-snapshot").json()
    attempt = first.store.prepare_queued(first.config.namespace)
    before = second.api.get(task["status_url"]).json()
    get = TaskRepository.get

    def reclaim_after_task_read(repository, task_id, **options):
        row = get(repository, task_id, **options)
        if repository.db is first.store.db:
            assert not options.get("lock")
            assert repository.db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
            assert cancel(second, before, "reclaim-during-read").status_code == 202
        return row

    with monkeypatch.context() as patch:
        patch.setattr(TaskRepository, "get", reclaim_after_task_read)
        detail = first.api.get(task["status_url"]).json()
    assert detail == before
    after = first.api.get(task["status_url"]).json()
    assert after["status"] == "CANCELLED" and after["attempts"][0]["cleanup_complete"]
    assert after["current_attempt_id"] == attempt["attempt_id"]


def running(controllers, source="artifact"):
    first, second = controllers
    response = create(first, source)
    assert response.status_code == 202, response.text
    task = response.json()
    # A second controller resumes the accepted task before a Job exists.
    second.service.reconcile_once()
    state = first.api.get(task["status_url"]).json()
    attempt = first.store.get(state["current_attempt_id"])
    assert attempt["task_id"] == task["id"] and state["attempts"][0]["attempt_no"] == 1
    _, auth, pod = cluster.start(second, attempt)
    return task, first.store.get(attempt["attempt_id"]), auth, pod


def test_repeated_observation_on_two_controllers_keeps_duplicate_fenced(controllers):
    first, second = controllers
    _, attempt, _, owner = running(controllers, "duplicate")
    key = attempt["attempt_id"]
    job = first.kube.objects["jobs"][attempt["job_name"]]
    duplicate = first.kube.pod(job, name="duplicate")
    assert not first.store.observe_pod(key, duplicate)
    duplicate["status"] = {"phase": "Failed", "reason": "OutOfcpu"}
    for observer in (second, first, second):
        assert not observer.store.observe_pod(key, duplicate)
        rows = [p for p in observer.store.pods(key) if p["uid"] == duplicate["metadata"]["uid"]]
        assert len(rows) == 1 and rows[0]["requires_exit"] == 1 and rows[0]["terminal"] == 0
    assert owner["metadata"]["uid"] == first.store.get(key)["pod_uid"]
    duplicate["status"] = {"phase": "Failed", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 1}}}]}
    assert second.store.observe_pod(key, duplicate)


def worker_finished(controller, attempt, pod):
    pod["status"] = {
        "phase": "Succeeded",
        "containerStatuses": [{"name": "worker", "state": {"terminated": {"exitCode": 0}}}],
    }
    controller.kube.objects["jobs"][attempt["job_name"]]["status"] = {
        "conditions": [{"type": "Complete", "status": "True"}]
    }


def test_confirmed_exit_without_an_input_claim_does_not_authorize_pod_deletion(controllers):
    first, second = controllers
    _, attempt, _, pod = running(controllers, "exit-without-claim")
    worker_finished(first, attempt, pod)
    key = attempt["attempt_id"]
    assert first.store.observe_pod(key, pod)
    with pytest.raises(AttemptFenced):
        second.store.authorize_delete(key, "Pod", pod["metadata"]["name"], pod["metadata"]["uid"])
    assert first.executor.reconcile(key)["cleanup_complete"]


def terminal(controller, attempt, pod):
    worker_finished(controller, attempt, pod)
    assert controller.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]


@pytest.mark.parametrize("first_action", ["cancel", "publish", "race"])
def test_cancel_and_verified_publication_share_a_transaction_boundary(controllers, first_action):
    first, second = controllers
    task, attempt, auth, pod = running(controllers)
    receipt = sealed_probe_result(first.config, attempt)
    first.executor.publish(attempt["attempt_id"], result=receipt, **auth)
    second.executor.publish(attempt["attempt_id"], result=receipt, **auth)
    terminal(first, attempt, pod)
    current = first.api.get(task["status_url"]).json()
    assert current["status"] == "FINALIZING"
    handle = RemoteHandle(RemoteWorkerRunner(first.service), attempt, None)

    def promote():
        try:
            assert handle.wait(timeout=0, allow_failure=first_action == "publish").json("result.json") == {
                "answer": 42
            }
            return True
        except (AttemptFenced, RuntimeError) as exc:
            assert "cancel" in str(exc).lower() or "publication" in str(exc).lower()
            return False

    def stop():
        return cancel(second, current, "stop").status_code

    if first_action == "race":
        promoted, status = concurrent([promote, stop])
    elif first_action == "cancel":
        status = stop()
        promoted = promote()
    else:
        promoted = promote()
        status = stop()
    final = second.api.get(task["status_url"]).json()
    assert (promoted, status, final["status"]) in {(True, 409, "SUCCEEDED"), (False, 202, "CANCELLED")}
    with second.store.unit_of_work():
        assert second.store.db.execute("SELECT count(*) FROM result_candidates").fetchone()[0] == 1
        assert second.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == int(promoted)
        assert second.store.db.execute("SELECT count(*) FROM artifact_manifests").fetchone()[0] == int(promoted)
        assert (
            second.store.db.execute("SELECT count(*) FROM task_events").fetchone()[0]
            == second.store.db.execute("SELECT count(*) FROM outbox").fetchone()[0]
        )
    if promoted:
        assert promote()
        assert second.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
    observation = second.store.db.execute("SELECT pod_uid,job_uid,eligible FROM observed_pods").fetchone()
    assert observation == {"pod_uid": pod["metadata"]["uid"], "job_uid": attempt["job_uid"], "eligible": True}
    proof = second.store.db.execute("SELECT evidence FROM reclamation_evidence").fetchone()[0]
    assert proof["pod_uid"] == observation["pod_uid"] and proof["containerStatuses"][0]["exit"] == 0


def test_verified_failure_output_is_available_for_diagnosis_only(controllers):
    first, second = controllers
    task, attempt, auth, pod = running(controllers)
    receipt = sealed_probe_result(first.config, attempt, status="failed")
    first.executor.publish(attempt["attempt_id"], result=receipt, **auth)
    terminal(first, attempt, pod)
    handle = RemoteHandle(RemoteWorkerRunner(second.service), attempt, None)
    assert handle.wait(timeout=0, allow_failure=True).json("result.json") == {"answer": 42}
    assert second.api.get(task["status_url"]).json()["status"] == "FAILED"
    assert second.store.db.execute("SELECT outcome FROM result_candidates").fetchone()[0] == "failed"
    assert second.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 0


def test_capture_promotion_keeps_both_attempts_locked_across_controllers(controllers):
    from psycopg.errors import LockNotAvailable
    from local_platform.generation.cluster_capture import _promotion_guards

    first, second = controllers
    with ExitStack() as stack:
        results = []
        for name in ("capture-source", "publication-source"):
            _, attempt, auth, pod = running(controllers, source=name)
            receipt = sealed_probe_result(first.config, attempt)
            first.executor.publish(attempt["attempt_id"], result=receipt, **auth)
            terminal(first, attempt, pod)
            handle = RemoteHandle(RemoteWorkerRunner(first.service), attempt)
            results.append(stack.enter_context(handle.wait(timeout=0)))
        with _promotion_guards(*results):
            for result in results:
                with pytest.raises(LockNotAvailable), second.store.database.connection.transaction():
                    second.store.db.execute("SET LOCAL lock_timeout='200ms'")
                    with second.store.guard_attempt(result.handle.attempt_id):
                        pytest.fail("Competing controller obtained an attempt during publication")
        for result in results:
            with second.store.guard_attempt(result.handle.attempt_id):
                assert second.store.get(result.handle.attempt_id)["cleanup_complete"]


def test_verified_output_survives_secret_collection_failure_across_controllers(controllers, monkeypatch):
    from local_platform.cluster_execution.models import ClusterUnavailable

    first, second = controllers
    task, attempt, auth, pod = running(controllers)
    receipt = sealed_probe_result(first.config, attempt)
    first.executor.publish(attempt["attempt_id"], result=receipt, **auth)
    worker_finished(first, attempt, pod)
    transport = first.kube.transport
    original = transport.handle_request

    def unavailable(request):
        if request.method == "DELETE" and "/secrets/" in request.url.path:
            raise httpx.ReadTimeout("Secret deletion reply lost", request=request)
        return original(request)

    handle = RemoteHandle(RemoteWorkerRunner(second.service), attempt, None)
    with monkeypatch.context() as patch:
        patch.setattr(transport, "handle_request", unavailable)
        assert handle.wait(timeout=0).json("result.json") == {"answer": 42}
        assert handle.attempt["cleanup_complete"] and not handle.attempt["objects_cleaned"]
        with pytest.raises(ClusterUnavailable, match="transport unavailable"):
            first.executor.reconcile(attempt["attempt_id"])
    first.service.reconcile_once()
    assert handle.attempt["objects_cleaned"]
    assert handle.wait(timeout=0).json("result.json") == {"answer": 42}
    assert len(first.api.get(task["status_url"]).json()["attempts"]) == 1
    assert second.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1


def test_expired_lease_cannot_renew_or_publish_and_does_not_release_attempt(controllers):
    first, second = controllers
    task, attempt, auth, _ = running(controllers)
    first.store.db.execute("UPDATE worker_leases SET expires_at=clock_timestamp()-interval '1 second'")
    with pytest.raises(AttemptFenced, match="LEASE_EXPIRED"):
        second.executor.heartbeat(attempt["attempt_id"], **auth)
    with pytest.raises(AttemptFenced, match="LEASE_EXPIRED"):
        first.executor.publish(
            attempt["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth
        )
    assert second.store.get(attempt["attempt_id"])["result"] is None
    state = first.api.get(task["status_url"]).json()
    assert not state["attempts"][0]["cleanup_complete"]
    assert first.store.db.execute("SELECT count(*) FROM result_candidates").fetchone()[0] == 0


def test_queue_deadline_expires_without_creating_an_attempt(controllers):
    first, second = controllers
    task = create(first, "expired").json()
    first.store.db.execute(
        "UPDATE tasks SET queue_deadline_at=clock_timestamp()-interval '1 second' WHERE id=%s", (task["id"],)
    )
    second.service.reconcile_once()
    done = first.api.get(task["status_url"]).json()
    assert done["status"] == "EXPIRED" and done["stop_reason"] == "QUEUE_DEADLINE" and not done["attempts"]
    assert not first.kube.objects["jobs"]
    assert all(row[0] == 0 for row in second.store.db.execute("SELECT queued FROM queue_limits"))
