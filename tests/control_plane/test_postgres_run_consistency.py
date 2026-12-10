"""Run transitions, keyed replays and compact projections on real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from queue import Queue
from threading import RLock
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from local_platform.runs.batches import install_routes
from local_platform.runs.api import mount_run_queries
from local_platform.runs.manager import Manager
from local_platform.runs.repository import Store


@pytest.fixture
def stores(postgres_credentials, monkeypatch, tmp_path):
    credential, _ = postgres_credentials
    activate(credential, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    with ExitStack() as stack:
        replicas = [Store(tmp_path / name) for name in ("first", "second")]
        for replica in replicas:
            stack.callback(replica.db.close)
        yield (*replicas, credential)


def wait_for_writer(db, pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if db.execute("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=%s AND NOT granted)", (pid,)).fetchone()[0]:
            return
        time.sleep(.01)
    pytest.fail("The second writer did not reach the database lock")


def test_concurrent_replay_returns_committed_run_and_cancel_preserves_success(stores):
    first, second, credential = stores
    pid = second.db.connection.info.backend_pid
    manager = SimpleNamespace(store=second, proc_lock=RLock(), processes={}, policy_processes={})
    with ThreadPoolExecutor(1) as pool, connect(credential) as observer:
        with first.db:
            run, created = first.create({}, {}, "shared-key")
            assert created
            replay = pool.submit(second.create, {}, {}, "shared-key")
            wait_for_writer(observer, pid)
        assert replay.result() == (run, False)
        assert first.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        first.update(run["id"], status="running")
        with first.db:
            finished = first.update(run["id"], status="succeeded", result={"success": True})
            cancel = pool.submit(Manager.cancel, manager, run["id"])
            wait_for_writer(observer, pid)
        assert cancel.result() == finished == second.get(run["id"])
        assert second.logs(run["id"])["lines"] == []
        assert observer.execute("SELECT state FROM business_work WHERE lane='run' AND source_id=%s",
                                (run["id"],)).fetchone()[0] == "SUCCEEDED"


def test_postgres_batch_routes_preserve_frozen_order_and_replay(stores):
    store, _, _ = stores
    ids = [f"task-{i}" for i in range(12)]
    catalog = [{"id": "libero", "backends": [{"id": "mujoco"}], "tasks": [{"id": item} for item in ids]}]
    manager = SimpleNamespace(store=store, inspect=lambda: (catalog, {}), prepare=lambda spec: None,
                              config=dict, queue=Queue(), cancel=lambda rid: store.update(rid, status="cancelled"))
    app = FastAPI()
    install_routes(app, manager)
    mount_run_queries(app, lambda: store, store.directory)
    with TestClient(app) as client:
        body, headers = {"benchmark_id": "libero"}, {"Idempotency-Key": "ordered-batch"}
        response = client.post("/api/batches", json=body, headers=headers)
        assert response.status_code == 202, response.text
        batch = response.json()
        location = "/api/batches/" + batch["id"]
        assert client.post("/api/batches", json=body, headers=headers).json()["id"] == batch["id"]
        assert manager.queue.qsize() == len(ids)
        message = "subprocess\x00output and literal \\u0000 \\N \\B"
        store.update(batch["run_ids"][0], status="succeeded", error=message,
                     result={"episodes": [{"success": True, "note": message}]})
        view = client.get(location).json()
        assert view["runs"][0]["error"] == message
        assert [run["task_id"] for run in view["runs"]] == ids
        assert all("result" not in run and "execution_binding" not in run for run in view["runs"])
        assert client.get("/api/batches").json()["items"] == [view]
        grouped = client.get("/api/runs", params={"group_batches": True}).json()
        summary, = grouped["items"]
        assert grouped["total"] == 1 and summary["id"] == batch["id"]
        assert summary["status"] == view["status"] and summary["finished_tasks"] == 1
        matches = client.get("/api/runs", params={"group_batches": True, "query": "Task-10"}).json()["items"]
        assert [(run["task_id"], run["check_batch_id"]) for run in matches] == [(ids[10], batch["id"])]
        assert client.post(location + "/cancel").json()["cancelled_tasks"] == len(ids) - 1


def test_sqlite_run_creation_obeys_enclosing_rollback(tmp_path):
    store = Store(tmp_path)
    try:
        with pytest.raises(RuntimeError), store.write_transaction():
            run, _ = store.create({}, {}, "rolled-back")
            assert store.get(run["id"])["id"] == run["id"]
            raise RuntimeError("discard outer unit of work")
        assert store.db.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
        with store.write_transaction():
            kept, _ = store.create({}, {}, "kept")
            with pytest.raises(ValueError), store.write_transaction():
                store.create({}, {}, "inner-failure")
                raise ValueError("discard inner unit of work")
        assert store.db.execute("SELECT id FROM runs").fetchall()[0][0] == kept["id"]
        assert store.db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
    finally:
        store.db.close()


def test_keyed_session_is_idle_outside_transactions_reused_and_fenced(stores):
    from fastapi import HTTPException

    store, _, credential = stores
    sessions = store.db.sessions
    with sessions.borrow() as db:
        pid = db.info.backend_pid
    for _ in range(2):
        with sessions.keyed("stable", 918) as check, connect(credential) as observer:
            assert observer.execute("SELECT state,xact_start FROM pg_stat_activity WHERE pid=%s", (pid,)).fetchone() == ("idle", None)
            check()
    with pytest.raises(HTTPException) as lost:
        with sessions.keyed("stable", 918) as check, connect(credential) as observer:
            assert observer.execute("SELECT pg_terminate_backend(%s, 2000)", (pid,)).fetchone()[0]
            check()
    assert lost.value.status_code == 503
    with sessions.keyed("stable", 918) as check:
        check()


def test_idle_session_reconnects_and_unrelated_body_error_preserves_lock_session(stores):
    from psycopg import OperationalError

    store, _, credential = stores
    sessions = store.db.sessions
    with sessions.borrow() as db:
        old = db.info.backend_pid
    with connect(credential) as observer:
        assert observer.execute("SELECT pg_terminate_backend(%s, 2000)", (old,)).fetchone()[0]
    with sessions.keyed("stable", 918) as check:
        check()
    with sessions.borrow() as db:
        replacement = db.info.backend_pid
        assert replacement != old
    with pytest.raises(OperationalError, match="other connection"):
        with sessions.keyed("stable", 918):
            raise OperationalError("other connection")
    with sessions.borrow() as db:
        assert db.info.backend_pid == replacement
