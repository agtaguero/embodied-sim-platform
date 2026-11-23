"""Real PostgreSQL leadership, independent API credentials, and a simulated Kubernetes API."""

from contextlib import ExitStack, closing
import threading
import time
from uuid import uuid4

import httpx
import pytest

from local_platform.app.orchestrator import Orchestrator
from local_platform.app.orchestrator_health import probes
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.migration.importer import activate
from local_platform.persistence.business_queue import BusinessQueue
from local_platform.persistence.controller_lease import ControllerLease, check_write, domain_term
from local_platform.persistence.domain import connect_domain
from local_platform.persistence.postgres import connect
from tests.cluster_execution import test_postgres_tasks as tasks
from tests.control_plane import test_postgres_split as split

base_rig = tasks.base_rig
controllers = tasks.controllers
api_db = split.api_db


def test_takeover_fences_old_ledger_domain_and_mutations_but_preserves_attempt(
    postgres_credentials, controllers, api_db, tmp_path, monkeypatch
):
    from psycopg import Error
    from psycopg.errors import InsufficientPrivilege

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    first, second = controllers
    task_id = tasks.create(first, "failover").json()["task_id"]
    with ExitStack() as stack:
        primary = stack.enter_context(closing(Orchestrator(first.executor, lease_seconds=30)))
        standby = stack.enter_context(closing(Orchestrator(second.executor, lease_seconds=30)))
        assert primary.health()["role"] == "primary" and not standby.reconcile_once()
        address = stack.enter_context(probes(standby, 0, host="127.0.0.1"))
        with httpx.Client(base_url=f"http://{address[0]}:{address[1]}", trust_env=False) as probe:
            assert probe.get("/readyz").json()["role"] == "standby"
            assert probe.get("/livez").status_code == 200
            assert probe.post("/elect").status_code == 501
        primary.reconcile_once()
        attempt = first.store.list()[0]
        with domain_term(tmp_path, primary.term):
            old_domain = stack.enter_context(closing(connect_domain(tmp_path / "platform.sqlite3", "runs")))
        admin = stack.enter_context(closing(connect(credential)))
        role = stack.enter_context(closing(connect(api_db[0])))
        with pytest.raises(InsufficientPrivilege):
            role.execute("UPDATE controller_leases SET expires_at=clock_timestamp()")
        assert BusinessQueue(first.store).own_lane("run") == primary.term.holder
        admin.execute("UPDATE controller_leases SET expires_at=clock_timestamp() WHERE singleton")
        assert standby.reconcile_once() and standby.term.epoch == primary.term.epoch + 1
        with pytest.raises(Error) as stale:
            with first.store.unit_of_work():
                pytest.fail("stale controller entered a write unit of work")
        assert stale.value.sqlstate == "P0410"
        with pytest.raises(Error) as stale_domain:
            old_domain.connection.execute("UPDATE runs SET status='failed' WHERE false")
        assert stale_domain.value.sqlstate == "P0410"
        with pytest.raises(Error) as stale_request:
            first.executor.client.delete_job(attempt["job_name"], uid=attempt["job_uid"])
        assert stale_request.value.sqlstate == "P0410"
        assert BusinessQueue(second.store).own_lane("run") == standby.term.holder
        unchanged = second.store.get(attempt["attempt_id"])
        assert unchanged["job_uid"] == attempt["job_uid"] and unchanged["fencing_token"] == attempt["fencing_token"]
        assert len(first.kube.objects["jobs"]) == 1
        assert admin.execute("SELECT count(*) FROM task_attempts WHERE task_id=%s", (task_id,)).fetchone() == (1,)
        assert admin.execute("SELECT issued_epoch FROM execution_intents WHERE operation='CREATE_JOB'").fetchone() == (
            primary.term.epoch,
        )
        with pytest.raises(AttemptFenced):
            second.store.authorize_delete(attempt["attempt_id"], "Job", attempt["job_name"], attempt["job_uid"])


def test_disconnected_primary_reports_replacement_and_standby_recovers_same_attempt(
    postgres_credentials, controllers
):
    import psycopg

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    first, second = controllers
    task_id = tasks.create(first, 'database-disconnect').json()['task_id']
    with connect(credential) as admin, ExitStack() as incumbent:
        candidate = incumbent.enter_context(closing(Orchestrator(second.executor, lease_seconds=30)))
        candidate.reconcile_once()
        attempt, = admin.execute('SELECT current_attempt_id FROM tasks WHERE id=%s', (task_id,)).fetchone()
        assert attempt
        epoch = candidate.term.epoch
        with closing(Orchestrator(first.executor, lease_seconds=30)) as standby:
            own_pid = second.store.db.execute('SELECT pg_backend_pid()').fetchone()[0]
            assert admin.execute('SELECT pg_terminate_backend(%s, 5000)', (own_pid,)).fetchone()[0]
            with pytest.raises(psycopg.OperationalError):
                second.store.db.execute('SELECT 1')
            with probes(candidate, 0, host='127.0.0.1') as address:
                with httpx.Client(base_url=f'http://{address[0]}:{address[1]}', trust_env=False) as probe:
                    assert probe.get('/livez').status_code == probe.get('/readyz').status_code == 503
            assert standby.health()['live'] and not standby.campaign()
            incumbent.close()
            assert standby.reconcile_once() and standby.term.epoch > epoch
            assert first.store.get(attempt)['attempt_id'] == attempt
            assert admin.execute('SELECT attempt_id FROM task_attempts WHERE task_id=%s', (task_id,)).fetchall() == [(attempt,)]


def test_write_waiting_for_lease_lock_rechecks_database_clock(postgres_credentials):
    from psycopg import Error

    credential, _ = postgres_credentials
    with (
        closing(ControllerLease(credential, 3)) as election,
        closing(connect(credential)) as writer,
        connect(credential) as lock,
    ):
        election.campaign().bind(writer)
        result = []
        started = threading.Event()

        def blocked_write():
            with writer.transaction():
                started.set()
                try:
                    check_write(writer)
                except Error as exc:
                    result.append(exc.sqlstate)

        with lock.transaction():
            lock.execute("SELECT epoch FROM controller_leases WHERE singleton FOR UPDATE")
            lock.execute("UPDATE controller_leases SET expires_at=clock_timestamp()+interval '200 milliseconds'")
            worker = threading.Thread(target=blocked_write)
            worker.start()
            assert started.wait(2)
            time.sleep(0.3)
        worker.join(3)
        assert result == ["P0410"] and not election.renew()


def test_inflight_controller_write_allows_renewal_but_blocks_new_ownership(postgres_credentials):
    credential, _ = postgres_credentials
    with closing(ControllerLease(credential)) as primary, closing(ControllerLease(credential)) as spare:
        term = primary.campaign()
        primary.db.execute("SET statement_timeout='300ms'")
        spare.db.execute("SET statement_timeout='300ms'")
        with connect(credential) as writer, writer.transaction():
            term.bind(writer)
            check_write(writer)
            assert primary.renew()
            assert spare.campaign() is None
            with connect(credential) as admin:
                admin.execute("UPDATE controller_leases SET expires_at=clock_timestamp()")
            assert spare.campaign() is None
        replacement = spare.campaign()
        assert replacement and replacement.epoch == term.epoch + 1
        assert not primary.renew()


def test_refused_freeze_does_not_scan_locked_domain_tables(postgres_credentials, tmp_path, monkeypatch):
    from psycopg.conninfo import make_conninfo
    from local_platform.migration.reverse import freeze_target
    from local_platform.persistence.freeze import claim_application_root

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    root = tmp_path / "control"
    root.mkdir()
    claim_application_root(root).close()
    operator = tmp_path / "operator-dsn"
    operator.write_text(make_conninfo(owner.read_text().strip(), options="-c statement_timeout=300"))
    with closing(ControllerLease(owner)) as leader, connect(owner) as held, held.transaction():
        assert leader.campaign()
        held.execute("LOCK TABLE sim_runs.runs IN ACCESS EXCLUSIVE MODE")
        with pytest.raises(RuntimeError, match="elected orchestrator"):
            freeze_target(operator, root)
        assert leader.renew()


def test_freeze_requires_drained_leadership_and_preserves_the_recovery_point(postgres_credentials, tmp_path, monkeypatch):
    from local_platform.persistence.freeze import claim_application_root
    from local_platform.migration.reverse import freeze_target

    db = postgres_credentials[0]
    activate(db, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    root = tmp_path / "control"
    root.mkdir()
    claim_application_root(root).close()
    with closing(ControllerLease(db)) as old:
        assert old.campaign()
        with pytest.raises(RuntimeError, match="elected orchestrator"):
            freeze_target(db, root)
    freeze_target(db, root)
    with connect(db) as restored, closing(ControllerLease(db)) as standby:
        before = restored.execute("SELECT l.epoch,l.expires_at,a.updated_at FROM controller_leases l,domain_authority a").fetchone()
        assert standby.campaign() is None and not standby.authority_open
        freeze_target(db, root)
        assert before == restored.execute("SELECT l.epoch,l.expires_at,a.updated_at FROM controller_leases l,domain_authority a").fetchone()


@pytest.mark.parametrize("create_response_lost", [False, True])
def test_new_leader_recovers_intent_before_admitting_the_next_task(
    controllers, postgres_credentials, monkeypatch, create_response_lost
):
    from local_platform.cluster_execution.kubernetes import KubernetesTransportUnavailable

    first, second = controllers
    before = tasks.create(first, "older").json()
    after = tasks.create(first, "newer").json()
    with closing(Orchestrator(first.executor, lease_seconds=30)) as old, closing(Orchestrator(second.executor)) as new:
        attempt = first.store.prepare_queued(first.config.namespace)
        aid, name = attempt["attempt_id"], attempt["job_name"]
        assert first.store.get(aid)["task_id"] == before["task_id"]
        if create_response_lost:
            original_post, original_get = first.executor.client.create_job, first.executor.client.get_job
            posted = []

            def lost_post(document):
                posted.append(original_post(document)["metadata"]["uid"])
                raise KubernetesTransportUnavailable("Injected lost create response")

            def unreadable(name):
                if posted:
                    raise KubernetesTransportUnavailable("Injected readback outage")
                return original_get(name)

            monkeypatch.setattr(first.executor.client, "create_job", lost_post)
            monkeypatch.setattr(first.executor.client, "get_job", unreadable)
            with pytest.raises(KubernetesTransportUnavailable):
                first.executor.dispatch_attempt(aid)
            assert (
                first.store.db.execute(
                    "SELECT state FROM execution_intents WHERE attempt_id=%s AND operation='CREATE_JOB'", (aid,)
                ).fetchone()[0]
                == "UNKNOWN"
            )
        with connect(postgres_credentials[0]) as db:
            db.execute("UPDATE controller_leases SET expires_at=clock_timestamp()")
            assert new.campaign() and new.term.epoch == old.term.epoch + 1
            assert new.recover()
            assert (
                db.execute("SELECT current_attempt_id FROM tasks WHERE id=%s", (after["task_id"],)).fetchone()[0]
                is None
            )
            proof = second.store.get(aid)
            assert proof["job_uid"] == first.kube.objects["jobs"][name]["metadata"]["uid"]
            if create_response_lost:
                assert posted == [proof["job_uid"]]
            creates = [c for c in first.kube.calls if c.method == "POST" and c.url.path.endswith("/jobs")]
            assert len(creates) == 1
            assert db.execute(
                "SELECT count(*) FROM task_attempts WHERE task_id=%s", (before["task_id"],)
            ).fetchone() == (1,)


def test_replayed_finish_reads_sealed_reply_after_pod_exit_before_reclamation(controllers):
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
    from local_platform.cluster_execution.session import COMMAND_PROTOCOL, issued_capture_command
    from local_platform.generation.cluster_capture import CaptureTransport
    from tests.cluster_execution.sealed_result import sealed_probe_result

    first, _ = controllers
    task, attempt, auth, pod = tasks.running(controllers)
    aid = attempt["attempt_id"]
    command_id = str(uuid4())
    request = {
        "command_id": command_id,
        "expected_revision": 0,
        "sequence": 1,
        "operation": "finish",
        "session_id": aid,
    }
    reply = {"command_id": command_id, "session_id": aid, "sequence": 1, "response": {"ok": True, "terminal": True}}
    sealed = sealed_probe_result(
        first.config, attempt, output_files={"capture-command-result.json": {"request": request, "reply": reply}}
    )
    first.executor.publish(aid, result=sealed, **auth)
    tasks.worker_finished(first, attempt, pod)
    handle = RemoteHandle(RemoteWorkerRunner(first.service), attempt)
    assert not handle.attempt["cleanup_complete"]
    bridge = CaptureTransport(handle)
    bridge.session = {"protocol": COMMAND_PROTOCOL, "port": 1}
    for key in (command_id, command_id, str(uuid4())):
        token = issued_capture_command.set({"id": key, "sequence": 1, "replayed": True, "recovering_finish": True})
        try:
            if key == command_id:
                assert bridge.command("finish") == reply["response"]
            else:
                with pytest.raises(AttemptFenced, match="Sealed capture command differs"):
                    bridge.command("finish")
        finally:
            issued_capture_command.reset(token)
    assert handle.attempt["cleanup_complete"] and handle.attempt["cancelled_at"] is None
    assert (
        first.store.db.execute("SELECT count(*) FROM publications WHERE task_id=%s", (task["id"],)).fetchone()[0] == 1
    )


def test_takeover_retries_broken_attempt_without_blocking_unrelated_work(controllers, monkeypatch):
    from local_platform.cluster_execution.models import ClusterUnavailable

    prior, replacement = controllers
    stuck = tasks.create(prior, "unavailable-placement").json()
    prior.service.reconcile_once()
    with prior.store.unit_of_work(read_only=True) as work:
        broken = work.tasks.get(stuck['id'])['current_attempt_id']
    queued = tasks.create(replacement, "independent").json()
    reconcile = replacement.executor.reconcile

    def unavailable(identifier, **options):
        if identifier == broken:
            raise ClusterUnavailable('Configured placement unavailable')
        return reconcile(identifier, **options)

    monkeypatch.setattr(replacement.executor, 'reconcile', unavailable)
    with closing(Orchestrator(replacement.executor)) as owner:
        assert owner.reconcile_once()
        assert owner.recovered
        with prior.store.unit_of_work(read_only=True) as work:
            assert work.tasks.get(queued['id'])['current_attempt_id']
            assert work.tasks.get(stuck['id'])['current_attempt_id'] == broken
        assert 'Configured placement unavailable' in prior.store.get(broken)['last_error']


def test_rate_limited_attempt_is_retried_with_no_new_watch_hint(controllers, monkeypatch):
    from local_platform.cluster_execution.kubernetes import KubernetesError

    first, _ = controllers
    task = tasks.create(first, "limited").json()
    with closing(Orchestrator(first.executor)) as owner:
        owner.reconcile_once()
        attempt = first.store.list()[0]
        original = first.executor.client.get_job
        requests = []

        def once_limited(name):
            requests.append(name)
            if len(requests) == 1:
                raise KubernetesError("GET", "jobs", 429)
            return original(name)

        monkeypatch.setattr(first.executor.client, "get_job", once_limited)
        for _ in range(3):
            owner.reconcile_once(attempt_ids={attempt["attempt_id"]})
        assert requests == [attempt["job_name"]]
        assert not first.store.get(attempt["attempt_id"])["cleanup_complete"]
        time.sleep(1.05)
        owner.reconcile_once(attempt_ids=set())
        assert requests == [attempt["job_name"]] * 2 and not owner.service.retry_deadlines
        assert (
            first.store.db.execute("SELECT count(*) FROM task_attempts WHERE task_id=%s", (task["id"],)).fetchone()[0]
            == 1
        )
