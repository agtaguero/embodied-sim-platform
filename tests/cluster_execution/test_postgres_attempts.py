"""PostgreSQL ledger with real transactions; Kubernetes responses use the existing test API."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import math
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from local_platform.cluster_execution import AttemptStore, ClusterExecutor, KubernetesClient
from local_platform.cluster_execution.api import mount_cluster_execution_api
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
from local_platform.cluster_execution.service import ClusterService
from local_platform.persistence.postgres import migrate
from tests.cluster_execution import test_executor as cluster

base_rig = cluster.rig


def request(profile):
    return {
        "profile_id": profile.id,
        "profile_sha256": profile.sha256,
        "image_digest": profile.image,
        "handler": "cpu.probe",
        "payload": {},
        "requirements": profile.resources.to_dict(),
        "callback_url": "https://controller.example",
        "deadline_seconds": profile.wall_seconds,
    }


def test_concurrent_ledger_creation_and_nested_rollback(postgres_credentials, base_rig, tmp_path):
    with ExitStack() as stack:
        stores = [stack.enter_context(closing(AttemptStore.from_environment(tmp_path))) for _ in range(4)]
        barrier = threading.Barrier(len(stores))
        spec = request(base_rig.profile)

        def submit(store):
            barrier.wait(timeout=10)
            return store.create(scope="tests", run_id="concurrent", namespace="tests", request=spec)

        with ThreadPoolExecutor(max_workers=len(stores)) as workers:
            attempts = list(workers.map(submit, stores))
        assert len({a["attempt_id"] for a in attempts}) == 1
        attempt = attempts[0]
        with pytest.raises(AttemptConflict, match="different frozen"):
            stores[1].create(
                scope="tests",
                run_id="concurrent",
                namespace="tests",
                request={**spec, "payload": {"different": True}},
            )
        with pytest.raises(RuntimeError, match="abort"):
            with stores[0].transaction(attempt_id=attempt["attempt_id"]):
                stores[0].cancel(attempt["attempt_id"])
                assert stores[0].get(attempt["attempt_id"])["cleanup_complete"]
                assert not stores[1].get(attempt["attempt_id"])["cleanup_complete"]
                raise RuntimeError("abort")
        assert stores[1].get(attempt["attempt_id"]) == attempt
        assert stores[0].unreclaimed_run_ids("tests") == {"concurrent"}
        cancelled = stores[2].cancel(attempt["attempt_id"])
        assert cancelled["revision"] > attempt["revision"]
        assert not stores[0].unreclaimed_run_ids("tests")
        assert len(stores[3].list()) == 1
        next_attempt = stores[3].create(
            scope="tests", run_id="concurrent", namespace="tests", request=spec, retry=True
        )
        assert next_attempt["fencing_token"] > cancelled["fencing_token"]
        assert next_attempt["task_id"] == attempt["task_id"]
        assert [
            a["attempt_no"] for a in stores[1].task_detail(attempt["task_id"], project="default")["attempts"]
        ] == [1, 2]
        with pytest.raises(AttemptFenced, match="superseded"):
            stores[0].cancel(attempt["attempt_id"])
        assert stores[1].get(next_attempt["attempt_id"])["state"] == "prepared"


def test_idempotency_namespace_and_frozen_signed_number(postgres_credentials, base_rig, tmp_path):
    from local_platform.cluster_execution.models import document_digest

    with closing(AttemptStore.from_environment(tmp_path)) as store:
        spec = {**request(base_rig.profile), "payload": {"gain": -0.0}}
        with store.unit_of_work() as work:
            store.db.execute(
                "INSERT INTO queue_limits(category,name,capacity,queue_wait_seconds) VALUES('project','other',3,60)"
            )
            records = [
                work.tasks.accept(project, actor, "same", "tests", source, spec, operation=op)
                for project, actor, op, source in (
                    ("default", "team", "submit", "source"),
                    ("default", "different", "submit", "another"),
                    ("other", "team", "submit", "source"),
                    ("default", "team", "other-operation", "separate"),
                )
            ]
            assert len({row["id"] for row in records}) == 4
        # Dispatch the first frozen request via the normal versioned-queue path.
        attempt = store.prepare_queued("tests")
        assert attempt["request_sha256"] == document_digest({"scope": "tests", "run_id": "source", **spec})
        assert math.copysign(1, attempt["envelope"]["payload"]["gain"]) == -1


def test_public_cluster_task_and_callback_survive_new_controller_connection(
    postgres_credentials, base_rig, tmp_path, monkeypatch
):
    def client(config):
        return KubernetesClient(
            "https://kube.example", config.namespace, client=httpx.Client(transport=base_rig.kube.transport)
        )

    monkeypatch.setattr(KubernetesClient, "from_configuration", staticmethod(client))

    def application(stack):
        executor = stack.enter_context(closing(ClusterExecutor.from_configuration(tmp_path, base_rig.config)))
        app = FastAPI()
        mount_cluster_execution_api(app, ClusterService(executor))
        return executor, stack.enter_context(TestClient(app))

    body = {"scope": "tests", "run_id": "public", "handler": "cpu.probe", "payload": {}}
    with ExitStack() as stack:
        executor, api = application(stack)
        response = api.post("/api/cluster-execution/tasks", json=body)
        assert response.status_code == 202, response.text
        accepted = response.json()
        attempt_id = accepted["attempt_id"]
        token = executor.store.worker_token(attempt_id)
        assert executor.store.db.execute("SELECT worker_token IS NULL FROM remote_attempts").fetchone()[0]
        pod = base_rig.kube.pod(base_rig.kube.objects["jobs"][accepted["job_name"]])
        fields = {"fencing_token": accepted["fencing_token"], "pod_uid": pod["metadata"]["uid"]}
        url = "/api/cluster-execution/attempts/" + attempt_id
        headers = {"Authorization": "Bearer " + token}
        evidence = {
            "schema": "sim-platform-bootstrap.v1",
            "cpu_slots": 1,
            "cpu_quota_slots": 1,
            "memory_limit_mib": 512,
            "ephemeral_storage_free_mib": 1000,
            "gpu_devices": [],
            "cuda_visible_uuids": [],
            "image_digest": base_rig.profile.image,
        }
        assert (
            api.post(url + "/start", json={**fields, "evidence": evidence}, headers=headers).status_code == 200
        )
    with ExitStack() as stack:
        executor, api = application(stack)
        assert executor.store.worker_token(attempt_id) == token
        assert api.post("/api/cluster-execution/tasks", json=body).json()["attempt_id"] == attempt_id
        assert api.post(url + "/heartbeat", json=fields, headers=headers).status_code == 200
        assert api.post(url + "/cancel").status_code == 200
        late = {**fields, "result": {"status": "succeeded", "cleanup_complete": True}}
        assert api.post(url + "/result", json=late, headers=headers).status_code == 403
        assert not executor.reconcile(attempt_id)["cleanup_complete"]
        pod["status"] = {
            "phase": "Succeeded",
            "containerStatuses": [{"name": "worker", "state": {"terminated": {"exitCode": 0}}}],
        }
        base_rig.kube.objects["jobs"][accepted["job_name"]]["status"] = {
            "conditions": [{"type": "Complete", "status": "True"}]
        }
        assert executor.reconcile(attempt_id)["state"] == "cancelled"
        assert len(base_rig.kube.objects["jobs"]) == len(executor.store.list()) == 1
    # The key is a stable controller-side secret; a different configured key must fail closed.
    postgres_credentials[1].write_bytes(b"x" * 32)
    with closing(AttemptStore.from_environment(tmp_path)) as reopened:
        with pytest.raises(AttemptFenced, match="mounted credential"):
            reopened.worker_token(attempt_id)


def test_changed_schema_is_rejected_before_new_work(postgres_credentials, tmp_path):
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    assert migrate(credential) >= 1
    with connect(credential) as db:
        db.execute("UPDATE schema_migrations SET sha256='incompatible' WHERE version=1")
    with pytest.raises(RuntimeError, match="Incompatible PostgreSQL schema"):
        AttemptStore.from_environment(tmp_path)
    with pytest.raises(RuntimeError, match="altered"):
        migrate(credential)
