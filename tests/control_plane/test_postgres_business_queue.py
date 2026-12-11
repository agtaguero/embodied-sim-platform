"""Public business routes and worker dispatch share a real PostgreSQL admission ledger."""

from contextlib import ExitStack, closing
import queue
import threading
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced
from local_platform.migration.importer import activate
from local_platform.persistence.business_queue import BusinessQueue, current_work, executing
from local_platform.persistence.postgres import application_connections, connect
from local_platform.worker_resources import DispatchPool
from tests.cluster_execution import test_postgres_tasks as tasks
from tests.data_assets import test_official_acquisition as acquisition
from tests.generation import test_generation_batches as batches
from tests.generation import test_generation_service as generation
from tests.native_execution import test_maniskill_native_service as maniskill
from tests.native_execution import test_robotwin_serial_service as robotwin

base_rig = tasks.base_rig
controllers = tasks.controllers
generation_source = generation.setup
native_source = robotwin.fixture
maniskill_source = maniskill.fixture
batch_source = batches.env
acquisition_source = acquisition.bundle


@pytest.fixture
def active(postgres_credentials, monkeypatch):
    activate(postgres_credentials[0], empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    with ExitStack() as resources, application_connections(resources):
        yield postgres_credentials[0]


def test_native_stream_and_task_compete_without_partial_run(active, controllers, request):
    manager, _, plan, client = request.getfixturevalue("native_source")
    controller, second = controllers
    route = "/api/robotwin-serial-executions"
    frozen = client.post(route, json={"plan_id": plan["id"], "model_id": "current"})
    assert frozen.status_code == 201, frozen.text
    execution = frozen.json()
    url = f"{route}/{execution['id']}/streams/{execution['streams'][0]['stream_id']}/execute"
    with connect(active) as db:
        db.execute("UPDATE queue_limits SET capacity=1")
        receipt = tasks.create(controller, "full").json()
        blocked = client.post(url, json={})
        assert (blocked.status_code, blocked.json()["detail"]) == (429, "QUEUE_FULL")
        assert db.execute("SELECT count(*) FROM sim_runs.runs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM business_work").fetchone()[0] == 0
        assert tasks.cancel(second, receipt, "release").status_code == 202
        queued = client.post(url, json={})
        assert queued.status_code == 200, queued.text
        run_id = queued.json()["streams"][0]["run_id"]
        assert tasks.create(second, "other").status_code == 429
        detail = second.api.get("/api/v2/business-work/run/" + run_id).json()["rounds"][0]
        assert detail["state"] == "QUEUED" and detail["tasks"] == []
        db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp() WHERE id=%s", (detail["id"],))
        BusinessQueue(second.store).maintain(reconcile_counts=True)
        assert manager.store.get(run_id)["error"] == "QUEUE_DEADLINE"
        detail = second.api.get("/api/v2/business-work/run/" + run_id).json()["rounds"][0]
        assert detail["state"] == "EXPIRED" and detail["tasks"] == []
        assert db.execute("SELECT count(*) FROM remote_attempts").fetchone()[0] == 0
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]


def test_generation_and_staging_share_capacity_before_creating_files(active, controllers, request, monkeypatch):
    service, client, _ = request.getfixturevalue("generation_source")
    controller, second = controllers
    frozen = generation.plan(client)
    # Hold the dispatcher at its normal entry so this test can examine the accepted job before compute.
    service.dispatch_pool.close()
    service.stop.clear()
    monkeypatch.setattr(service.manager.compute_lock, "cluster_execution", controller.service)
    ledger = BusinessQueue(controller.store)
    with connect(active) as db:
        db.execute("UPDATE queue_limits SET capacity=1")
        before = set(service.root.rglob("candidates.json"))
        with ledger.reserve("task:test", "input-first"):
            rejected = generation.submit(client, frozen, "same")
            assert (rejected.status_code, rejected.json()["detail"]) == (429, "QUEUE_FULL")
            assert tasks.create(second, "second").status_code == 429
            assert set(service.root.rglob("candidates.json")) == before
            assert db.execute("SELECT count(*) FROM generation_jobs").fetchone()[0] == 0
        saved = generation.submit(client, frozen, "same")
        assert saved.status_code == 202, saved.text
        job_id = saved.json()["id"]
        assert generation.submit(client, frozen, "same").json()["id"] == job_id
        assert tasks.create(second, "still-full").status_code == 429
        detail = second.api.get("/api/v2/business-work/generation/" + job_id).json()["rounds"][0]
        assert detail["state"] == "QUEUED"
        assert db.execute("SELECT count(*) FROM input_reservations").fetchone()[0] == 0
        db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp() WHERE id=%s", (detail["id"],))
        document = db.execute("SELECT contents FROM domain_documents WHERE namespace='jobs' AND name=%s",
                              (job_id + ".json",)).fetchone()
        import json
        raw = json.dumps({**json.loads(bytes(document[0])), "diagnostic": "native\0tail"}).encode()
        db.execute("UPDATE domain_documents SET contents=%s, sha256=encode(sha256(%s),'hex') "
                   "WHERE namespace='jobs' AND name=%s", (raw, raw, job_id + ".json"))
        ledger.maintain()
        retained = db.execute("SELECT contents FROM domain_documents WHERE namespace='jobs' AND name=%s",
                              (job_id + ".json",)).fetchone()
        assert json.loads(bytes(retained[0]))["diagnostic"] == "native\0tail"
        assert client.get("/api/generations/" + job_id).json()["stopped_reason"] == "QUEUE_DEADLINE"
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]


def test_dispatch_after_lost_wakeup_and_cancel_linked_worker(active, controllers):
    first, second = controllers
    ledger = BusinessQueue(first.store)
    from local_platform.persistence.domain_postgres import DomainConnection
    with closing(DomainConnection(active, "runs")) as domain, connect(active) as db:
        with domain:
            domain.execute("""INSERT INTO runs(id,status,created_at,payload)
                VALUES('durable','queued','date','{"id":"durable","status":"queued"}')""")
        db.execute("UPDATE queue_limits SET capacity=1")
        finished = threading.Event()
        observed = []

        def dispatch(source):
            with ledger.reserve("task:test", source):
                got = tasks.create(first, source)
                # An HTTP server thread never inherits the controller's context implicitly.
                # Use the internal runner's actual transaction to exchange the reserved slot.
                assert got.status_code == 429
                request = first.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=first.profile.id)
                child = first.store.accept_task("test", source, "internal", request)
            observed.append((source, current_work(), child["id"]))
            finished.set()

        capacity = SimpleNamespace(cluster_execution=first.service, assert_owner=lambda: None)
        pool = DispatchPool(queue.Queue(), dispatch, capacity, threading.Event(), "pg-test", business_lane="run")
        pool.start()
        try:
            assert finished.wait(6)
        finally:
            pool.close()
        [(source, parent, child)] = observed
        assert source == "durable"
        detail = second.api.get("/api/v2/business-work/run/durable").json()["rounds"][0]
        assert detail["id"] == parent and detail["tasks"][0]["task_id"] == child
        with domain:
            domain.execute("""UPDATE runs SET status='cancelled',payload='{"id":"durable","status":"cancelled"}'
                WHERE id='durable'""")
        assert second.api.get("/api/v2/tasks/" + child).json()["status"] == "CANCELLED"
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]
        assert not db.execute("SELECT 1 FROM remote_attempts").fetchall()
        with executing(parent), pytest.raises(AttemptFenced, match="no longer authorized"):
            with ledger.reserve("task:test", "late"):
                pytest.fail("cancelled parent obtained new input staging")


@pytest.mark.parametrize("temporarily_unavailable", [False, True])
def test_deferred_publication_reclaims_the_same_durable_work_after_another_dispatch(
    active, controllers, monkeypatch, temporarily_unavailable
):
    from local_platform.persistence.domain_postgres import DomainConnection
    first, _ = controllers
    monkeypatch.setattr("local_platform.worker_resources.remote_dispatch_limit", lambda _: 1)
    capacity = SimpleNamespace(cluster_execution=first.service, assert_owner=lambda: None)
    order = []
    failed, second_ran, finished = threading.Event(), threading.Event(), threading.Event()
    with closing(DomainConnection(active, "runs")) as domain:
        def submit(identifier):
            with domain:
                domain.execute("INSERT INTO runs(id,status,created_at,payload) VALUES(?,'queued','date',?)",
                               (identifier, '{"id":"' + identifier + '","status":"queued"}'))

        submit("first")
        if not temporarily_unavailable:
            submit("second")

        def dispatch(identifier):
            order.append((identifier, current_work()))
            if len(order) == 1:
                pool.defer_publication(identifier, .2, lambda: pytest.fail("durable claims use their original owner"))
            elif identifier == "second":
                second_ran.set()
            elif len(order) == 3:
                finished.set()

        pool = DispatchPool(queue.Queue(), dispatch, capacity, threading.Event(), "deferred-pg", business_lane="run")
        retry = pool.business_queue.retry_claim
        def retry_when_readable(*args):
            if temporarily_unavailable and not second_ran.is_set():
                failed.set()
                raise OSError("fixture temporary failure before reopening owned work")
            return retry(*args)
        monkeypatch.setattr(pool.business_queue, "retry_claim", retry_when_readable)
        pool.start()
        try:
            if temporarily_unavailable:
                assert failed.wait(4)
                submit("second")
            assert finished.wait(8)
            assert [source for source, _ in order] == ["first", "second", "first"]
            assert order[0][1] == order[2][1] != order[1][1]
            ledger = BusinessQueue(first.store)
            assert ledger.latest("run", "first")["round"] == 1
            assert ledger.read("run", "first")["rounds"][0]["tasks"] == []
        finally:
            pool.close()


def test_bulk_native_admission_rolls_back_every_stream(active, controllers, request):
    from tests.native_execution.test_maniskill_native_service import multi_seed_execution

    fixture = request.getfixturevalue("maniskill_source")
    manager, _, _, _, _, _, _, client = fixture
    frozen = multi_seed_execution(fixture)
    url = "/api/maniskill-executions/" + frozen["id"] + "/execute-pending"
    with connect(active) as db:
        db.execute("UPDATE queue_limits SET capacity=2")
        rejected = client.post(url, json={"wall_seconds": 200})
        assert (rejected.status_code, rejected.json()["detail"]) == (429, "QUEUE_FULL")
        assert manager.queue.empty()
        for table in ("sim_runs.runs", "sim_runs.logs", "sim_runs.maniskill_attempt_state", "business_work"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
        db.execute("UPDATE queue_limits SET capacity=3")
        accepted = client.post(url, json={"wall_seconds": 200})
        assert accepted.status_code == 200, accepted.text
        ids = [stream["run_id"] for stream in accepted.json()["streams"]]
        assert len(set(ids)) == 3 and set(ids) == {r[0] for r in db.execute("SELECT source_id FROM business_work")}
        assert tasks.create(controllers[1], "other-pool").status_code == 429
        assert [s["run_id"] for s in client.post(url, json={}).json()["streams"]] == ids
        assert client.post("/api/maniskill-executions/" + frozen["id"] + "/cancel").status_code == 200
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]


def test_asset_and_batch_charge_at_their_original_http_action(active, controllers, request):
    from tests.generation.test_generation_batches import batch, ref, plan

    bundle = request.getfixturevalue("acquisition_source")
    assets, _, version, _, _, _, client = bundle
    env = request.getfixturevalue("batch_source")
    saved = batch(env, [ref(plan(env))])
    route = "/api/generation-batches/" + saved["id"]
    spec = {"version_id": version["id"], "max_storage_bytes": 8 * 1024**2, "max_expanded_bytes": 4 * 1024**2,
            "minimum_free_bytes": 0, "max_seconds": 60}
    headers = {"Idempotency-Key": "asset-once"}
    with connect(active) as db:
        db.execute("UPDATE queue_limits SET capacity=1")
        original = client.post("/api/official-acquisitions", json=spec, headers=headers)
        assert original.status_code == 202, original.text
        operation = original.json()["id"]
        assert client.post("/api/official-acquisitions", json=spec, headers=headers).json()["id"] == operation
        denied = env.client.post(route + "/start", headers={"Idempotency-Key": "start-once"})
        assert (denied.status_code, denied.json()["detail"]) == (429, "QUEUE_FULL")
        assert env.client.get(route).json()["status"] == "READY"
        assert client.post("/api/official-acquisitions/" + operation + "/cancel").json()["status"] == "CANCELLED"
        assert not assets.references(version["id"])["items"]
        accepted = env.client.post(route + "/start", headers={"Idempotency-Key": "start-once"})
        assert accepted.status_code == 202, accepted.text
        assert tasks.create(controllers[0], "also-full").status_code == 429
        assert controllers[1].api.get("/api/v2/business-work/batch/" + saved["id"]).json()["rounds"][0]["state"] == "QUEUED"
        db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp() WHERE lane='batch'")
        BusinessQueue(controllers[0].store).maintain()
        assert env.client.get(route).json()["reason"] == "QUEUE_DEADLINE"


def test_lost_controller_staging_fences_old_ticket_and_keeps_deadline(active, controllers):
    first, second = (BusinessQueue(c.store) for c in controllers)
    from local_platform.persistence.domain_postgres import DomainConnection
    with closing(DomainConnection(active, "runs")) as domain, connect(active) as db:
        with domain:
            domain.execute("""INSERT INTO runs VALUES('recover','queued','date','{"id":"recover","status":"queued"}')""")
        old = first.own_lane("run")
        work = first.claim("run", old)
        with pytest.raises(AttemptConflict, match="already owns"):
            second.own_lane("run")
        with executing(work["id"], old), first.reserve("task:test", "recover"):
            first.release_lane("run")
            new = second.own_lane("run")
            recovered = second.claim("run", new)
            assert (recovered["id"], recovered["queue_deadline_at"]) == (work["id"], work["queue_deadline_at"])
            with pytest.raises(AttemptFenced, match="authorized"):
                with first.reserve("task:test", "late"):
                    pytest.fail()
            with executing(work["id"], new), second.reserve("task:test", "recover"):
                db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp() WHERE id=%s", (work["id"],))
                db.execute("UPDATE input_reservations SET deadline_at=clock_timestamp()")
                second.maintain(reconcile_counts=True)
                assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
                assert db.execute("SELECT count(*) FROM input_reservations").fetchone()[0] == 0
            second.release_lane("run")
        assert db.execute("SELECT status FROM sim_runs.runs WHERE id='recover'").fetchone()[0] == "failed"
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]


@pytest.mark.parametrize("cancel,placement", [(False, False), (True, False), (False, True)])
def test_dispatcher_restart_reattaches_exact_attempt_and_sealed_result(active, controllers, cancel, placement):
    import time
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    from tests.cluster_execution.sealed_result import sealed_probe_result

    first, second = controllers
    if placement:
        from dataclasses import replace
        from local_platform.cluster_execution.configuration import ClusterProfile
        from tests.cluster_execution.test_profile_v2 import cpu_profile
        profile = ClusterProfile.from_dict(cpu_profile(first.profile))
        for kind, name in (("priorityclasses", "sim-batch"), ("runtimeclasses", "sim-runc")):
            first.kube.objects[kind] = {name: {"metadata": {"name": name}, "preemptionPolicy": "Never"}}
        for ctl in controllers:
            ctl.executor.configuration = replace(ctl.config, profiles={profile.id: profile})
    for ctl in controllers:
        ctl.service.durable_dispatch = True
        ctl.service.interval = .05
    from local_platform.persistence.domain_postgres import DomainConnection
    with closing(DomainConnection(active, "runs")) as domain, connect(active) as db:
        with domain:
            domain.execute("""INSERT INTO runs VALUES('one','queued','date','{"id":"one","status":"queued"}')""")
        saw_handle, published = threading.Event(), threading.Event()
        handles = []

        def start_pool(ctl):
            def dispatch(source):
                runner = RemoteWorkerRunner(ctl.service)
                handle = runner.begin("test", source, "cpu.probe", {}, inputs={"frozen.bin": b"fixed bytes"})
                handles.append(handle.attempt_id)
                saw_handle.set()
                try:
                    verified = handle.wait(timeout=8)
                except Exception:
                    if not cancel:
                        raise
                    return
                assert verified.json("result.json") == {"answer": 42}
                with closing(DomainConnection(active, "runs")) as writer, writer:
                    writer.execute("""UPDATE runs SET status='succeeded',payload='{"id":"one","status":"succeeded"}'
                        WHERE id=?""", (source,))
                handle.cleanup_inputs()
                published.set()
            capacity = SimpleNamespace(cluster_execution=ctl.service, assert_owner=lambda: None)
            return DispatchPool(queue.Queue(), dispatch, capacity, threading.Event(), "pg-probe", business_lane="run").start()

        pool = start_pool(first)
        try:
            deadline = time.monotonic() + 7
            while not saw_handle.is_set() and time.monotonic() < deadline:
                second.service.reconcile_once()
                saw_handle.wait(.05)
            assert saw_handle.is_set()
            attempt = first.store.get(handles[0])
            _, auth, pod = tasks.cluster.start(first, attempt)
            attempt = first.store.get(handles[0])
            first.service.detaching = True
        finally:
            pool.close()
        assert not attempt["cleanup_complete"] and first.store.get(handles[0])["cancelled_at"] is None
        saw_handle.clear()
        pool = start_pool(second)
        try:
            assert saw_handle.wait(5) and handles == [attempt["attempt_id"]] * 2
            receipt = sealed_probe_result(second.config, attempt)
            if cancel:
                with domain:
                    domain.execute("""UPDATE runs SET status='cancelled',payload='{"id":"one","status":"cancelled"}'
                        WHERE id='one'""")
                state = second.api.get("/api/v2/business-work/run/one").json()["rounds"][0]
                assert state["state"] == "CANCELLING"
                assert second.store.pending_stops() == [attempt["attempt_id"]]
                with pytest.raises(AttemptFenced):
                    first.executor.publish(attempt["attempt_id"], result=receipt, **auth)
                second.executor.cancel(attempt["attempt_id"])
            else:
                second.executor.publish(attempt["attempt_id"], result=receipt, **auth)
            tasks.worker_finished(second, attempt, pod)
            second.executor.reconcile(attempt["attempt_id"])
            if not cancel:
                assert published.wait(5)
            BusinessQueue(second.store).maintain()
            final = first.api.get("/api/v2/business-work/run/one").json()["rounds"][0]
            assert final["state"] == ("CANCELLED" if cancel else "SUCCEEDED")
            assert len(final["tasks"]) == 1 and final["tasks"][0]["current_attempt_id"] == handles[0]
            if not cancel:
                assert second.executor.cancel(handles[0])["state"] == "succeeded"
                assert second.store.get(handles[0])["cancelled_at"] is None
            assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == int(not cancel)
            assert db.execute("SELECT count(*) FROM task_attempts WHERE reclaimed").fetchone()[0] == 1
        finally:
            second.service.detaching = True
            pool.close()


def test_standalone_orchestrator_consumes_domain_row_without_http_or_local_compute(active, controllers, tmp_path):
    import json
    import time
    from local_platform.app.orchestrator import Orchestrator
    from local_platform.runs.repository import Store

    first, _ = controllers
    # No target profile is frozen. The domain consumer must report the real qualification
    # failure and must not start the obsolete local Run or create a Kubernetes Job.
    from local_platform.persistence.domain_postgres import DomainConnection
    with closing(DomainConnection(active, "runs")) as domain, connect(active) as db:
        value = {"id": "unqualified", "status": "queued", "episodes": 1, "progress": 0,
                 "source_kind": "generic_run", "purpose": "environment", "created_at": "date"}
        with domain:
            domain.execute("INSERT INTO runs VALUES(?,?,?,?)", (value["id"], "queued", "date", json.dumps(value)))
        store = Store(tmp_path, database=domain)
        controller = Orchestrator(first.executor)
        controller.service.interval = .05
        stop = threading.Event()
        thread = threading.Thread(target=controller.run, args=(stop,))
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and store.get(value["id"])["status"] == "queued" and thread.is_alive():
                stop.wait(.05)
            report = store.get(value["id"])
            assert report["status"] == "failed" and "trusted profile" in report["error"]
            assert db.execute("SELECT count(*) FROM business_work WHERE state='FAILED'").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM remote_attempts").fetchone()[0] == 0
        finally:
            stop.set()
            thread.join(8)
            assert not thread.is_alive()
            controller.close()


def test_qualification_validation_and_composition_use_original_rows_and_counter_repair(active, controllers):
    import json

    queue = BusinessQueue(controllers[0].store)
    with connect(active) as db:
        for kind in ("vla", "robotwin", "robocasa"):
            body = {"id": kind, "diagnostic": "native\0tail", "status": "VALIDATING", "validation_stage": "queued", "cluster_model_kind": kind}
            db.execute("INSERT INTO sim_models.models(id,payload) VALUES(%s,%s)", (kind, json.dumps(body)))
        db.execute("""INSERT INTO sim_models.models(id,payload) VALUES('historical','{"status":"READY"}')""")
        db.execute("""INSERT INTO sim_external_validations.jobs(id,request_sha256,payload)
                      VALUES('probe','digest','{"id":"probe","status":"QUEUED"}')""")
        db.execute("""INSERT INTO sim_assets.composition_operations VALUES('join','key','digest','{"id":"join","status":"QUEUED"}')""")
        db.execute("""INSERT INTO sim_runs.runs VALUES('passive','queued','date',
                    '{"id":"passive","status":"queued","protocol_task_controller_id":"controller"}')""")
        assert {r[0] for r in db.execute("SELECT lane FROM business_work")} == {
            "qualification-vla", "qualification-robotwin", "qualification-robocasa", "external-validation", "composition"
        }
        db.execute("UPDATE queue_limits SET queued=0")
        queue.maintain(reconcile_counts=True)
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(5,), (5,)]
        db.execute("UPDATE business_work SET queue_deadline_at=clock_timestamp()")
        queue.maintain(reconcile_counts=True)
        assert db.execute("SELECT count(*) FROM business_work WHERE state='EXPIRED'").fetchone()[0] == 5
        assert all(json.loads(payload)["diagnostic"] == "native\0tail" and not json.loads(payload)["model_ready"] for (payload,) in
                   db.execute("SELECT payload FROM sim_models.models WHERE id<>'historical'"))
        assert json.loads(db.execute("SELECT payload FROM sim_external_validations.jobs").fetchone()[0])["status"] == "FAILED"
        assert json.loads(db.execute("SELECT record FROM sim_assets.composition_operations").fetchone()[0])["error"] == "QUEUE_DEADLINE"
        assert db.execute("SELECT count(*) FROM remote_attempts").fetchone()[0] == 0
        assert db.execute("SELECT queued FROM queue_limits").fetchall() == [(0,), (0,)]


def test_archive_filter_on_postgres_batch_history(active, request):
    batches.test_archive_filter_precedes_task_paging_and_keeps_job_history(request.getfixturevalue("batch_source"))
