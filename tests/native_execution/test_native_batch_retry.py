"""Batch recovery shares fresh verification, never native acceptance evidence."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Event

from fastapi import HTTPException
import pytest

from tests.native_execution.test_maniskill_native_service import multi_seed_execution


def failed_execution(maniskill_native_service_fixture, third="queued"):
    manager, facade, *_ = maniskill_native_service_fixture
    value = multi_seed_execution(maniskill_native_service_fixture)
    selected = value["streams"][:2] if third == "ready" else value["streams"]
    for stream in selected:
        facade.enqueue(value["id"], stream["stream_id"], {"wall_seconds": 100})
    value = facade.get(value["id"])
    for stream, status in zip(value["streams"], ["failed", "cancelled", third]):
        if stream["run_id"] and status != "queued":
            manager.store.update(stream["run_id"], status="failed" if status == "cleaning_up" else status)
    if third == "cleaning_up":
        manager.executing.add(value["streams"][2]["run_id"])
    return value


@pytest.mark.parametrize("third", ["queued", "succeeded", "ready", "cleaning_up"])
def test_batch_retry_preserves_other_streams_and_verifies_once(maniskill_native_service_fixture, third):
    manager, facade, _, _, _, _, calls, client = maniskill_native_service_fixture
    value = failed_execution(maniskill_native_service_fixture, third)
    before, queued = len(calls), manager.queue.qsize()
    url = f"/api/maniskill-executions/{value['id']}/retry-failed"
    response = client.post(url, json={"wall_seconds": 200})
    assert response.status_code == 200, response.text
    assert len(calls) == before + 1
    current = response.json()
    for old, new in zip(value["streams"][:2], current["streams"][:2]):
        assert old["run_id"] != new["run_id"] and new["status"] == "queued"
        assert manager.store.get(old["run_id"])["status"] in {"failed", "cancelled"}
        saved = manager.store.get(new["run_id"], private=True)
        assert saved["_maniskill_budget"]["wall_seconds"] == 200
        assert new["case_ids"] == old["case_ids"]
    assert current["streams"][2]["run_id"] == value["streams"][2]["run_id"]
    assert manager.queue.qsize() == queued + 2
    again = client.post(url, json={"wall_seconds": 200})
    assert again.status_code == 200
    assert len(calls) == before + 1 and manager.queue.qsize() == queued + 2
    if third == "cleaning_up":
        manager.executing.discard(value["streams"][2]["run_id"])


@pytest.mark.parametrize("change", ["cancel", "archive", "replace"])
def test_slow_retry_fences_cancellation_and_changed_attempts(maniskill_native_service_fixture, monkeypatch, change):
    manager, facade, raw, plans, *_ = maniskill_native_service_fixture
    value = failed_execution(maniskill_native_service_fixture)
    entered, release = Event(), Event()
    verify = raw._verify

    def slow(current):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return verify(current)

    monkeypatch.setattr(raw, "_verify", slow)
    before = manager.queue.qsize()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(facade.retry_failed, value["id"], {"wall_seconds": 200})
        assert entered.wait(5)
        try:
            if change == "cancel":
                facade.cancel(value["id"])
            elif change == "archive":
                plans.archive(value["plan_id"], True)
            else:
                facade.enqueue(value["id"], value["streams"][0]["stream_id"], {}, resume=True)
        finally:
            release.set()
        with pytest.raises(HTTPException) as error:
            pending.result(timeout=5)
        assert error.value.status_code == 409
    assert manager.queue.qsize() == before + (change == "replace")
    assert not facade.lifecycle.preflights


def test_batch_retry_rolls_back_all_new_attempts(maniskill_native_service_fixture):
    manager, facade, *_ = maniskill_native_service_fixture
    value = failed_execution(maniskill_native_service_fixture)
    before = manager.queue.qsize()
    with manager.store.db:
        manager.store.db.execute("""CREATE TRIGGER fail_retry_fixture BEFORE INSERT ON runs
            WHEN json_extract(NEW.payload,'$.seed')=2
            BEGIN SELECT RAISE(ABORT,'synthetic retry failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic retry failure"):
        facade.retry_failed(value["id"], {"wall_seconds": 200})
    assert manager.queue.qsize() == before
    assert [s["run_id"] for s in facade.get(value["id"])["streams"]] == [s["run_id"] for s in value["streams"]]


def test_retry_rechecks_one_remote_snapshot_after_preflight(maniskill_native_service_fixture, monkeypatch):
    manager, facade, raw, *_ = maniskill_native_service_fixture
    value = failed_execution(maniskill_native_service_fixture)
    before = manager.queue.qsize()
    # Both failed streams were initially free. Remote work appears on the second
    # while the verifier has released the lifecycle lock.
    snapshots = iter([set(), {value["streams"][1]["stream_id"]}])
    monkeypatch.setattr(raw, "_remote_active_streams", lambda: next(snapshots))
    with pytest.raises(HTTPException, match="预检期间配置尝试已变化"):
        facade.retry_failed(value["id"], {})
    assert manager.queue.qsize() == before
