"""Official export admission, retry and atomic job receipts across API replicas."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from fastapi.testclient import TestClient

from local_platform.app.split_api import create_api
from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
from local_platform.native.content import digest
from local_platform.persistence.business_queue import BusinessQueue
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_public_domains as domains

public_environment = domains.public_environment
objects = domains.objects
api_db = domains.api_db
base_rig = domains.base_rig


def test_member_replays_registration_across_api_restarts(public_environment, postgres_credentials,
                                                          api_db, tmp_path, monkeypatch):
    headers = {"Prefer": "respond-async", "Idempotency-Key": "first"}
    job = {"id": "gen-official", "plan_id": "plan-native", "lineage_id": "gen-official",
           "status": "succeeded", "dataset_id": "dataset-official", "purpose": "NATIVE_VALIDATION",
           "created_at": "2026-01-12T00:00:00Z"}
    location = "/api/generations/" + job["id"]
    path = location + "/validation"
    with TestClient(create_api(), headers=public_environment) as first:
        service = first.app.state.generation
        service.records.write(service._resource("plans", job["plan_id"]),
            {"id": job["plan_id"], "status": "READY", "sha256": "b" * 64, "request": {"purpose": job["purpose"]}})
        service.records.write(service._resource("jobs", job["id"]), job)
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(first.post, path, headers={**headers, "Idempotency-Key": key})
                       for key in ("first", "another-tab")]
            responses = [f.result(timeout=10) for f in futures]
        assert [r.status_code for r in responses] == [202, 202]
        assert responses[0].headers["Location"] == location
        first_id = responses[0].json()["id"]
        assert responses[1].json()["id"] == first_id
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "restarted-api"))
    with TestClient(create_api(), headers=public_environment) as member:
        assert member.get(location).json()["validation_registration"]["id"] == first_id
        with connect(postgres_credentials[0]) as db:
            assert not db.execute("SELECT has_column_privilege(%s,'native_export_registrations','phase','UPDATE')",
                                  (api_db[1],)).fetchone()[0]
            work_id, = db.execute("SELECT id FROM business_work WHERE lane='native-export' AND source_id=%s",
                                  (first_id,)).fetchone()
            db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp()-interval '1s' WHERE id=%s",
                       (work_id,))
            assert db.execute("SELECT expire_business_source(%s)", (work_id,)).fetchone() == (True,)
        # Only the key that created the attempt is the original idempotency key.
        first_key = next(key for key in ("first", "another-tab") if "vexport-" + digest([job["id"], key]) == first_id)
        expired = member.post(path, headers={**headers, "Idempotency-Key": first_key})
        assert expired.status_code == 200 and expired.json()["status"] == "EXPIRED"
        retry = member.post(path, headers={**headers, "Idempotency-Key": "retry"})
        assert retry.status_code == 202 and retry.json()["id"] != first_id
        assert member.get(location).json()["validation_registration"]["id"] == retry.json()["id"]
        with closing(PostgresAttemptStore(tmp_path / "controller",
                     database=PostgresAttemptDatabase(postgres_credentials[0], None))) as store:
            queue = BusinessQueue(store)
            owner = queue.own_lane("native-export")
            assert queue.claim("native-export", owner)["source_id"] == retry.json()["id"]
            assert queue.claim("native-export", owner) is None
        cancelled = member.post(path + "/" + retry.json()["id"] + "/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
        assert member.get(location).json()["validation_registration"]["status"] == "CANCELLED"
        fresh = member.post(path, headers={"Idempotency-Key": "after-cancellation"})
        assert fresh.status_code == 202 and fresh.json()["id"] != retry.json()["id"]
