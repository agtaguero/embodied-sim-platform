"""Paginated history and coordinated local run-data cleanup."""
from local_platform.app import factory as app_factory
from local_platform.runs import manager as run_manager
from local_platform.runs import repository as run_repository
from local_platform.runs import codec as run_codec
import json

import pytest

from local_platform import runtimes
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def client(tmp_path, monkeypatch):
    def start_without_dispatch(self):
        # Persisted history needs ownership and recovery, without executing queued runs.
        self.compute_lock.start()
        self._started = True
        try:
            self.store.recover()
        except BaseException:
            self.close()
            raise
    monkeypatch.setattr(run_manager.Manager, "start", start_without_dispatch)
    monkeypatch.setattr(runtimes, "get_catalog", lambda config: [])
    monkeypatch.setattr(runtimes, "probe_system", lambda config: {})
    with authenticated_client(app_factory.create_app(tmp_path / "data")) as instance:
        yield instance


def saved_run(client, *, status="succeeded", key=None, **fields):
    store = client.app.state.manager.store
    run, _ = store.create({"benchmark_id": "libero", "task_id": "task", "episodes": 1, **fields}, {}, key)
    store.log(run["id"], "persisted log")
    if status != "queued":
        store.update(run["id"], status=status, finished_at=run_codec.now(), result={"episodes": [{"success": True}]})
    return store.get(run["id"])


def attach_batch(client, runs):
    store = client.app.state.manager.store
    payload = {"id": "batch", "created_at": run_codec.now(), "benchmark_id": "libero", "suite": "all",
               "run_ids": [run["id"] for run in runs], "planned_tasks": len(runs),
               "requested_tasks": len(runs), "planned_episodes": len(runs)}
    with store.lock, store.db:
        store.db.execute("INSERT INTO benchmark_batches VALUES(?,?,?,?,?)",
                         ("batch", run_codec.now(), json.dumps(payload), "batch-key", "digest"))
    return "/api/batches/batch"


def test_pagination_searches_entire_history_and_overview_is_bounded(client):
    oldest = saved_run(client, task_id="RareTask")
    for index in range(204):
        saved_run(client, task_id=f"task-{index}", status="failed" if index % 2 else "succeeded")
    first = client.get("/api/runs?page_size=10").json()
    assert first["total"] == 205 and first["total_pages"] == 21
    assert first["page"] == 1 and len(first["items"]) == 10
    second = client.get("/api/runs?page=2&page_size=10").json()
    assert not {run["id"] for run in first["items"]} & {run["id"] for run in second["items"]}
    last = client.get("/api/runs?page=999&page_size=10").json()
    assert last["page"] == 21 and len(last["items"]) == 5
    match = client.get("/api/runs", params={"query": "RARETASK", "page_size": 10}).json()
    assert match["total"] == 1 and match["items"][0]["id"] == oldest["id"]
    assert client.get("/api/runs?status=failed&page_size=10").json()["total"] == 102
    empty = client.get("/api/runs?query=missing&page=3").json()
    assert empty == {"items": [], "total": 0, "page": 1, "page_size": 200, "total_pages": 1}
    overview = client.get("/api/overview").json()
    assert len(overview["runs"]) == 5 and overview["summary"]["total_runs"] == 205


def test_grouped_history_paginates_checks_and_finds_individual_members(client):
    children = [saved_run(client, task_id=f"member-{n}") for n in range(12)]
    failed = saved_run(client, status="failed", task_id="Needle%_")
    active = saved_run(client, status="running", task_id="active")
    attach_batch(client, [*children, failed, active])
    # Formal evaluation batches and older standalone runs remain individual records.
    separate = saved_run(client, task_id="separate", batch_id="formal-evaluation")
    def history(**params):
        response = client.get("/api/runs", params={"group_batches": "true", **params})
        assert response.status_code == 200, response.text
        return response.json()
    first = history(page_size=1)
    last = history(page=99, page_size=1)
    assert (first["total"], last["page"], last["total_pages"]) == (2, 2, 2)
    entries = first["items"] + last["items"]
    batch = next(item for item in entries if item.get("record_kind") == "batch")
    assert {item["id"] for item in entries} == {"batch", separate["id"]}
    assert (batch["status"], batch["planned_tasks"], batch["finished_tasks"], batch["failed_tasks"]) == ("running", 14, 13, 1)
    assert not {"payload", "runs", "run_ids"} & batch.keys()
    assert history(query="BATCH")["items"] == [batch]
    assert history(status="running")["items"] == [batch]
    matches = history(query="needLE%_", status="failed")["items"]
    assert [(run["id"], run["check_batch_id"]) for run in matches] == [(failed["id"], "batch")]
    assert history(query=children[0]["id"])["items"][0]["check_batch_id"] == "batch"
    assert history(query="Needle%_", status="succeeded")["total"] == 0
    assert client.get("/api/runs").json()["total"] == 15
    detail = client.get("/api/batches/batch").json()
    for key in ("status", "finished_tasks", "planned_tasks", "failed_tasks"):
        assert batch[key] == detail[key]


def test_grouped_history_retains_a_check_after_its_last_member_is_deleted(client):
    run = saved_run(client)
    attach_batch(client, [run])
    assert client.delete("/api/runs/" + run["id"]).status_code == 200
    page = client.get("/api/runs?group_batches=true&status=failed").json()
    assert page["total"] == 1
    item, = page["items"]
    assert (item["id"], item["finished_tasks"], item["deleted_tasks"], item["failed_tasks"]) == ("batch", 1, 1, 0)
    assert client.get("/api/batches/batch").json()["run_ids"] == []


def test_pagination_order_is_stable_for_equal_timestamps_and_query_is_literal(client):
    runs = [saved_run(client, task_id="Task%_", status="failed") for _ in range(3)]
    store = client.app.state.manager.store
    with store.lock, store.db:
        store.db.execute("UPDATE runs SET created_at='2026-01-01'")
    ids = [client.get(f"/api/runs?page={page}&page_size=1").json()["items"][0]["id"] for page in range(1, 4)]
    assert ids == sorted([run["id"] for run in runs], reverse=True)
    assert client.get("/api/runs", params={"query": "%_", "status": "failed"}).json()["total"] == 3
    assert client.get("/api/runs", params={"query": "' OR 1=1 --"}).json()["total"] == 0


@pytest.mark.parametrize("query", ["page=0", "page=-1", "page_size=0", "page_size=201", "status=unknown", "query=" + "x" * 301])
def test_invalid_pagination_is_rejected(client, query):
    assert client.get("/api/runs?" + query).status_code == 422


def test_delete_removes_artifacts_logs_idempotency_and_record(client):
    run = saved_run(client, key="old-key")
    manager = client.app.state.manager
    folder = manager.directory / "runs" / run["id"]
    folder.mkdir(parents=True)
    (folder / "recording.mp4").write_bytes(b"recording")
    (folder / "result.json").write_text("{}")
    response = client.delete(f"/api/runs/{run['id']}")
    assert response.status_code == 200 and response.json() == {"id": run["id"], "deleted": True}
    assert not folder.exists()
    assert client.get(f"/api/runs/{run['id']}").status_code == 404
    assert client.get(f"/api/runs/{run['id']}/logs").status_code == 404
    assert client.get(f"/api/runs/{run['id']}/artifacts/result.json").status_code == 404
    assert client.get("/api/runs").json()["total"] == 0
    assert client.get("/api/overview").json()["summary"]["total_runs"] == 0
    for table in ("runs", "logs", "idempotency"):
        assert manager.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert client.delete(f"/api/runs/{run['id']}").status_code == 404


@pytest.mark.parametrize("status", ["queued", "running"])
def test_delete_rejects_active_runs(client, status):
    run = saved_run(client, status=status)
    assert client.delete(f"/api/runs/{run['id']}").status_code == 409
    assert client.get(f"/api/runs/{run['id']}").status_code == 200


@pytest.mark.parametrize("barrier", ["executing", "processes", "policy_processes"])
def test_delete_rejects_terminal_run_until_execution_cleanup_exits(client, barrier):
    run = saved_run(client, status="cancelled")
    manager = client.app.state.manager
    collection = getattr(manager, barrier)
    if isinstance(collection, set):
        collection.add(run["id"])
    else:
        collection[run["id"]] = object()
    try:
        assert client.delete(f"/api/runs/{run['id']}").status_code == 409
    finally:
        if isinstance(collection, set):
            collection.discard(run["id"])
        else:
            collection.pop(run["id"])
    assert client.delete(f"/api/runs/{run['id']}").status_code == 200


def test_deleted_cancelled_queue_entry_does_not_kill_scheduler(client, monkeypatch):
    manager = client.app.state.manager
    removed = saved_run(client, status="cancelled")
    manager.queue.put(removed["id"])
    assert client.delete(f"/api/runs/{removed['id']}").status_code == 200
    next_run = saved_run(client, status="queued")
    executed = []
    monkeypatch.setattr(manager, "execute", lambda identifier: executed.append(identifier))
    manager._dispatch_run(removed["id"])
    manager._dispatch_run(next_run["id"])
    assert executed == [next_run["id"]]
    assert not manager.executing


def test_native_delete_checks_cleanup_outside_scheduler_lock_and_retains_unverified_run(client, monkeypatch):
    from threading import Thread
    manager = client.app.state.manager
    run = saved_run(client, source_kind="libero_native")
    acquired = []
    def check(_):
        def scheduler():
            with manager.proc_lock:
                acquired.append(True)
        thread = Thread(target=scheduler)
        thread.start()
        thread.join(timeout=2)
        assert acquired
        raise ValueError("invalid ownership record")
    monkeypatch.setattr(manager.run_handlers["libero_native"], "assert_stopped", check)
    response = client.delete("/api/runs/" + run["id"])
    assert response.status_code == 409 and "invalid ownership record" in response.json()["detail"]
    assert manager.store.get(run["id"])["status"] == "succeeded"


def test_deleted_batch_members_keep_original_coverage_and_disable_scores(client):
    success, failure = saved_run(client), saved_run(client, status="failed")
    route = attach_batch(client, [success, failure])
    assert client.delete(f"/api/runs/{failure['id']}").status_code == 200
    batch = client.get(route).json()
    score_key = "environment_success_rate"
    assert batch["planned_tasks"] == 2 and batch["run_ids"] == [success["id"]]
    assert batch["deleted_tasks"] == 1 and batch["finished_tasks"] == 2
    assert batch["coverage"] == .5 and batch[score_key] is None
    assert batch["status"] == "failed" and batch["results_complete"] is False
    assert batch["eligible_for_comparison"] is False
    assert client.delete(f"/api/runs/{success['id']}").status_code == 200
    empty = client.get(route).json()
    assert empty["run_ids"] == [] and empty["runs"] == []
    assert empty["deleted_tasks"] == 2 and empty["coverage"] == 0 and empty[score_key] is None
    assert empty["status"] == "failed"
    assert client.get(route.rsplit("/", 1)[0]).status_code == 200
    assert client.post(route + "/cancel").status_code == 200


def test_cleanup_failure_retains_record_logs_and_batch_members(client, monkeypatch):
    run = saved_run(client, key="keep-key")
    route = attach_batch(client, [run])
    manager = client.app.state.manager
    folder = manager.directory / "runs" / run["id"]
    folder.mkdir(parents=True)
    (folder / "result.json").write_text("{}")

    def fail(path):
        raise PermissionError("read-only")

    monkeypatch.setattr(run_repository.shutil, "rmtree", fail)
    response = client.delete(f"/api/runs/{run['id']}")
    assert response.status_code == 409
    assert client.get(f"/api/runs/{run['id']}").status_code == 200
    assert client.get(f"/api/runs/{run['id']}/logs").json()["lines"]
    assert client.get(route).json()["run_ids"] == [run["id"]]
    assert manager.store.db.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 1
    assert (folder / "result.json").exists()


@pytest.mark.parametrize("symlink_root", [False, True])
def test_cleanup_never_follows_run_directory_symlinks(client, tmp_path, symlink_root):
    run = saved_run(client)
    manager = client.app.state.manager
    external = tmp_path / "external"
    external.mkdir()
    evidence = external / "keep.txt"
    evidence.write_text("keep")
    root = manager.directory / "runs"
    if symlink_root:
        root.symlink_to(external, target_is_directory=True)
    else:
        root.mkdir()
        (root / run["id"]).symlink_to(external, target_is_directory=True)
    assert client.delete(f"/api/runs/{run['id']}").status_code == 409
    assert evidence.read_text() == "keep"
    assert client.get(f"/api/runs/{run['id']}").status_code == 200


def test_delete_without_output_directory_and_repeated_last_page_clamping(client):
    for _ in range(11):
        saved_run(client, status="cancelled")
    oldest = client.get("/api/runs?page=2&page_size=10").json()["items"][0]
    assert client.delete(f"/api/runs/{oldest['id']}").status_code == 200
    page = client.get("/api/runs?page=2&page_size=10").json()
    assert page["page"] == 1 and page["total_pages"] == 1 and len(page["items"]) == 10


def test_concurrent_member_cleanup_does_not_interrupt_batch_cancellation(client, monkeypatch):
    finished, queued = saved_run(client), saved_run(client, status="queued")
    route = attach_batch(client, [finished, queued])
    manager = client.app.state.manager
    original_cancel = manager.cancel

    def cancel_with_cleanup(identifier):
        if identifier == finished["id"]:
            manager.delete(identifier)
        return original_cancel(identifier)

    monkeypatch.setattr(manager, "cancel", cancel_with_cleanup)
    response = client.post(route + "/cancel")
    assert response.status_code == 200
    assert response.json()["cancelled_tasks"] == 1 and response.json()["deleted_tasks"] == 1
    assert manager.store.get(queued["id"])["status"] == "cancelled"
