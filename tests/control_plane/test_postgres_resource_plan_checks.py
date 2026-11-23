"""Two API connections and a restarting durable consumer. Model identity is a software fixture."""

from contextlib import ExitStack, closing
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.app.public_dispatch import PublicCapacity
from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
from local_platform.persistence.business_queue import BusinessQueue, executing
from local_platform.persistence.postgres import connect
from local_platform.resource_evaluation.api import mount_resource_evaluation_api
from local_platform.resource_evaluation.plan_checks import PlanChecks
from tests.control_plane import test_postgres_split as split
from tests.resources import test_resource_evaluation_service as evaluation

api_db = split.api_db
setup = evaluation.setup


@pytest.fixture(autouse=True)
def pg_domain(postgres_credentials, monkeypatch):
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import application_connections

    activate(postgres_credentials[0], empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(postgres_credentials[0]))
    with ExitStack() as owned, application_connections(owned):
        yield


def test_async_plan_reloads_replays_and_completes_one_plan(setup, postgres_credentials, api_db, tmp_path, monkeypatch):
    service, _, _, _, request, _, _ = setup
    monkeypatch.setattr("local_platform.resource_evaluation.plan_checks.current_target", lambda *_: "a" * 64)
    monkeypatch.setattr("local_platform.resource_evaluation.cluster.current_target", lambda *_: "a" * 64)
    with ExitStack() as replicas:

        def store(credential, name):
            return replicas.enter_context(
                closing(PostgresAttemptStore(tmp_path / name, database=PostgresAttemptDatabase(credential, None)))
            )

        def api_replica(name):
            ledger = store(api_db[0], name)
            queue = BusinessQueue(ledger)
            capacity = PublicCapacity(SimpleNamespace(executor=SimpleNamespace(store=ledger)))
            adapter = SimpleNamespace(manager=SimpleNamespace(compute_lock=capacity), _key=service._key)
            adapter.get_plan = service.get_plan
            adapter.plan_checks = PlanChecks(adapter, queue)
            app = FastAPI()
            mount_resource_evaluation_api(app, adapter)
            return replicas.enter_context(TestClient(app)), adapter.plan_checks

        first, one = api_replica("one")
        second, two = api_replica("two")
        path = "/api/resource-evaluation/plans"
        headers = {"Prefer": "respond-async", "Idempotency-Key": "freeze-one"}
        admitted = first.post(path, json=request, headers=headers)
        assert admitted.status_code == 202, admitted.text
        queued = admitted.json()
        location = admitted.headers["location"]
        assert queued["status"] == "queued" and queued["dispatch"]["task_ids"] == []
        version = request["instances"][0]["version_id"]
        assert (
            second.get("/api/resource-evaluation/plan-checks", params={"version_id": version}).json()["items"][0]["id"]
            == queued["id"]
        )
        assert second.post(path, json=request, headers=headers).json()["dispatch"] == queued["dispatch"]
        assert second.post(path, json={**request, "max_steps": 1}, headers=headers).status_code == 409
        assert second.get(location).json()["status"] == "queued"
        with one.cache_lock("same-target"), two.cache_lock("other-target") as separate:
            assert not separate.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,7342))", ("same-target",)
            ).fetchone()[0]
        with connect(postgres_credentials[0]) as db:
            assert not db.execute(
                "SELECT has_column_privilege(%s,'resource_plan_checks','phase','UPDATE')", (api_db[1],)
            ).fetchone()[0]
        queue = BusinessQueue(store(postgres_credentials[0], "controller"))
        service.plan_checks = PlanChecks(service, queue)
        old_owner = queue.own_lane("resource-plan")
        work = queue.claim("resource-plan", old_owner)
        queue.release_lane("resource-plan")
        new_owner = queue.own_lane("resource-plan")
        try:
            work2 = queue.claim("resource-plan", new_owner)
            assert work2["id"] == work["id"] == queued["dispatch"]["work_id"]
            with executing(work["id"], new_owner):
                service.plan_checks.execute(queued["id"])
            finished = second.get(location).json()
            assert (
                finished["status"] == "succeeded"
                and finished["finished_at"]
                and finished["dispatch"]["state"] == "SUCCEEDED"
            )
            actual = first.get(path + "/" + finished["plan_id"]).json()
            assert actual["planned_episodes"] == 1 and actual["request"]["instances"] == request["instances"]
            assert second.post(path, json=request, headers=headers).json() == finished
            with connect(postgres_credentials[0]) as db:
                assert db.execute("SELECT count(*) FROM sim_runs.evaluation_plans").fetchone() == (1,)
                assert db.execute("SELECT count(*) FROM business_work WHERE lane='resource-plan'").fetchone() == (1,)
                another = first.post(path, json=request, headers={**headers, "Idempotency-Key": "expire"}).json()
                db.execute(
                    "UPDATE business_work SET queue_deadline_at=clock_timestamp()-interval '1s' WHERE id=%s",
                    (another["dispatch"]["work_id"],),
                )
                assert db.execute(
                    "SELECT expire_business_source(%s)", (another["dispatch"]["work_id"],)
                ).fetchone() == (True,)
                assert second.get(location.replace(queued["id"], another["id"])).json()["status"] == "expired"
            changed = first.post(path, json=request, headers={**headers, "Idempotency-Key": "changed"}).json()
            monkeypatch.setattr("local_platform.resource_evaluation.cluster.current_target", lambda *_: "b" * 64)
            next_work = queue.claim("resource-plan", new_owner)
            with executing(next_work["id"], new_owner):
                service.plan_checks.execute(changed["id"])
            rejected = second.get(location.replace(queued["id"], changed["id"])).json()
            assert rejected["status"] == "failed" and "资格" in rejected["error"] and not rejected["plan_id"]
            with connect(postgres_credentials[0]) as db:
                assert db.execute("SELECT count(*) FROM sim_runs.evaluation_plans").fetchone() == (1,)
            with pytest.raises(HTTPException, match="幂等键"):
                service.create_plan({**request, "max_steps": 2}, "changed")
            sync = service.create_plan(request, "sync-first")
            replay = second.post(path, json=request, headers={**headers, "Idempotency-Key": "sync-first"})
            assert replay.status_code == 201 and replay.json()["id"] == sync["id"]
            assert (
                second.post(
                    path, json={**request, "max_steps": 2}, headers={**headers, "Idempotency-Key": "sync-first"}
                ).status_code
                == 409
            )
        finally:
            queue.release_lane("resource-plan")
