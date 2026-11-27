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
    with TestClient(app) as client:
        body, headers = {"benchmark_id": "libero"}, {"Idempotency-Key": "ordered-batch"}
        response = client.post("/api/batches", json=body, headers=headers)
        assert response.status_code == 202, response.text
        batch = response.json()
        location = "/api/batches/" + batch["id"]
        assert client.post("/api/batches", json=body, headers=headers).json()["id"] == batch["id"]
        assert manager.queue.qsize() == len(ids)
        store.update(batch["run_ids"][0], status="succeeded", result={"episodes": [{"success": True}]})
        view = client.get(location).json()
        assert [run["task_id"] for run in view["runs"]] == ids
        assert all("result" not in run and "execution_binding" not in run for run in view["runs"])
        assert client.get("/api/batches").json()["items"] == [view]
        assert client.post(location + "/cancel").json()["cancelled_tasks"] == len(ids) - 1
