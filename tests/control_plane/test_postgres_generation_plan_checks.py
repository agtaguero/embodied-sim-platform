"""Generation plan admission and publication across real PostgreSQL API roles."""
from contextlib import ExitStack, closing
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from types import SimpleNamespace
from threading import Event

from fastapi.testclient import TestClient

from local_platform.app.split_api import create_api
from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
from local_platform.generation_control.plan_checks import GenerationPlanChecks
from local_platform.generation_control.service import GenerationService
from local_platform.persistence.business_queue import BusinessQueue, executing
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_public_domains as domains

public_environment = domains.public_environment
objects = domains.objects
api_db = domains.api_db
base_rig = domains.base_rig


def test_check_receipt_survives_restart_without_duplicate_work(public_environment, postgres_credentials,
                                                                api_db, tmp_path, monkeypatch):
    config = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    doc = json.loads(config.read_bytes())
    profile = doc["profiles"][0]
    profile["handlers"] += ["generation.freeze", "cli.generation"]
    doc["routes"]["generation.sample"] = profile["id"]
    config.write_text(json.dumps(doc))
    recipe = {"id": "registered.sample", "provider": "sample", "task_id": "mini", "method": "SCRIPT_PLANNER",
              "available": False, "dependencies_ready": True, "execution": {"python": "/image/python"},
              "identity_sha256": "c" * 64}
    monkeypatch.setattr("local_platform.generation.catalog.recipe_definitions", lambda: [(recipe, None)])
    request = {"recipe_id": recipe["id"], "purpose": "NATIVE_VALIDATION", "target_episodes": 1, "max_candidates": 1}
    headers = {"Prefer": "respond-async", "Idempotency-Key": "freeze-this-form"}
    endpoint = "/api/generation-plans"
    with TestClient(create_api(), headers=public_environment) as first:
        admitted = first.post(endpoint, json=request, headers=headers)
        assert admitted.status_code == 202, admitted.text
        check = admitted.json()
        location = admitted.headers["location"]
        assert check["status"] == "queued" and check["dispatch"]["state"] == "QUEUED" and not check["plan_id"]
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "another-api"))
    with ExitStack() as stack:
        second = stack.enter_context(TestClient(create_api(), headers=public_environment))
        assert second.get(location).json() == check
        assert second.post(endpoint, json=request, headers=headers).json() == check
        assert second.post(endpoint, json={**request, "seed": 17}, headers=headers).status_code == 409
        assert second.get("/api/generation-plan-checks", params={"recipe_id":recipe["id"]}).json()["items"][0]["id"] == check["id"]
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(postgres_credentials[0]))
        ledger = stack.enter_context(closing(PostgresAttemptStore(tmp_path / "owner",
            database=PostgresAttemptDatabase(postgres_credentials[0], None))))
        queue = BusinessQueue(ledger)
        cluster = second.app.state.cluster_execution
        manager = SimpleNamespace(directory=tmp_path / "orchestrator", compute_lock=SimpleNamespace(), cluster_execution=cluster)
        service = GenerationService(manager, lambda: {})
        stack.callback(service.close)
        service.plan_checks = GenerationPlanChecks(service, queue)
        old_owner = queue.own_lane("generation-plan")
        original = queue.claim("generation-plan", old_owner)
        queue.release_lane("generation-plan")
        owner = queue.own_lane("generation-plan")
        stack.callback(queue.release_lane, "generation-plan")
        adopted = queue.claim("generation-plan", owner)
        assert adopted["id"] == original["id"] == check["dispatch"]["work_id"]
        with connect(postgres_credentials[0]) as db:
            assert not db.execute("SELECT has_column_privilege(%s,'generation_plan_checks','phase','UPDATE')",
                                  (api_db[1],)).fetchone()[0]
        route, target_profile, target_identity = service.plan_checks.target(recipe["id"])
        # The database publishes a real generation plan. The native preflight
        # value is a software fixture. No simulator or K8s Pod is launched here.
        def freeze(selected, identifier, target):
            assert (selected, identifier, target) == (recipe["id"], check["id"], target_identity)
            return {**recipe, "cluster": {"route":route, "profile_sha256":target_profile.sha256,
                                          "image_digest":target_profile.image, "worker_code_sha256":"b"*64}}
        with monkeypatch.context() as scope:
            scope.setattr(service.plan_checks, "freeze", freeze)
            waiting = Event()
            hosted = second.app.state.generation.plan_checks
            original_wait = hosted.wait_for_plan
            def observe_wait(identifier):
                waiting.set()
                return original_wait(identifier)
            scope.setattr(hosted, "wait_for_plan", observe_wait)
            with ThreadPoolExecutor(max_workers=1) as executor:
                replay = executor.submit(second.post, endpoint, json=request,
                                         headers={"Idempotency-Key":headers["Idempotency-Key"]})
                assert waiting.wait(5) and not replay.done()
                with executing(adopted["id"], owner):
                    service.plan_checks.execute(check["id"])
                legacy = replay.result(timeout=5)
                assert legacy.status_code == 201 and legacy.json()["status"] == "READY"
        done = second.get(location).json()
        assert done["status"] == "succeeded" and done["plan_id"] and done["dispatch"]["state"] == "SUCCEEDED", done
        plan = second.get(endpoint + "/" + done["plan_id"]).json()
        assert plan["status"] == "READY" and plan["request"]["target_episodes"] == 1
        assert second.post(endpoint, headers=headers, json=request).json() == done
        assert second.post(endpoint, headers={"Idempotency-Key":headers["Idempotency-Key"]}, json=request).json()["id"] == done["plan_id"]
        refused = second.post(endpoint, headers={**headers, "Idempotency-Key":"under-budget"},
                              json={**request, "target_episodes":2})
        assert refused.status_code == 422
        expiring = second.post(endpoint, headers={**headers, "Idempotency-Key":"expires"}, json=request).json()
        with connect(postgres_credentials[0]) as db:
            work_id = expiring["dispatch"]["work_id"]
            db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp()-interval '1s' WHERE id=%s", (work_id,))
            assert db.execute("SELECT expire_business_source(%s)", (work_id,)).fetchone() == (True,)
            assert db.execute("SELECT count(*) FROM generation_plans").fetchone() == (1,)
        assert second.get("/api/generation-plan-checks/" + expiring["id"]).json()["status"] == "expired"
