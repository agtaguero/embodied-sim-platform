"""Task-wide queue control with synthetic bindings; no GPU or native engines."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_lifecycle import bind_evaluation_lifecycle
from local_platform.robotwin_task_dispatch import mount_robotwin_task_dispatch_api
from local_platform.robotwin_execution.worker import ConfigurationBudget
from test_robotwin_execution_service import service, finish_candidate
from test_robotwin_queue_integration import wait_for


def bind(service):
    lifecycle, plans, _, facade, _ = bind_evaluation_lifecycle(service.manager, service.plans, None, service, None)
    service.manager.robotwin_execution = facade
    selection = deepcopy(service.test.plan["selection"])
    selection["configuration_ids"] = ["stack_blocks_two:easy", "stack_blocks_two:hard"]
    selection["overrides"].update(episodes=1, eval_seeds=[0])
    plan = plans.create({"name": "two synthetic configurations", "selection": selection})
    execution = facade.create({**service.test.payload, "plan_id": plan["id"]})
    app = FastAPI()
    dispatcher = mount_robotwin_task_dispatch_api(app, lifecycle, facade)
    return lifecycle, plans, facade, execution, app, dispatcher


@pytest.fixture
def task(service):
    lifecycle, plans, facade, execution, app, dispatcher = bind(service)
    with TestClient(app) as client:
        yield service, lifecycle, plans, facade, execution, client, dispatcher


def post(task, budget=None):
    service, _, _, _, execution, client, _ = task
    return client.post(f"/api/robotwin-executions/{execution['id']}/execute", json=budget or service.test.budget)


def run_rows(service):
    with service.store.lock:
        return service.store.db.execute("SELECT run_id,stream_id,request FROM robotwin_stream_runs ORDER BY rowid").fetchall()


def test_task_api_queues_all_in_frozen_order_and_repeat_only_skips(task):
    service, _, _, _, execution, _, _ = task
    expected = [stream["stream_id"] for stream in execution["streams"]]
    result = post(task)
    assert result.status_code == 200, result.text
    assert result.json()["dispatch"] == {"queued_stream_ids": expected, "skipped_stream_ids": [], "skipped": []}
    rows = run_rows(service)
    assert [row["stream_id"] for row in rows] == expected
    assert [service.manager.queue.get_nowait() for _ in rows] == [row["run_id"] for row in rows]
    for row in rows:
        run = service.store.get(row["run_id"], private=True)
        assert run["status"] == "queued" and not run["_robotwin_resume"]
        assert run["_robotwin_budget"] == service.test.budget
        service.prepare_run(row["run_id"])
    again = post(task).json()["dispatch"]
    assert again["queued_stream_ids"] == [] and again["skipped_stream_ids"] == expected
    assert {row["reason"] for row in again["skipped"]} == {"active"}
    assert len(run_rows(service)) == 2 and service.manager.queue.empty()


def test_complete_configuration_skipped_and_other_starts(task):
    service, _, _, _, execution, _, _ = task
    first, second = [item["stream_id"] for item in execution["streams"]]
    finish_candidate(service, execution, first, success=True)
    response = post(task)
    assert response.status_code == 200, response.text
    assert response.json()["dispatch"] == {"queued_stream_ids": [second], "skipped_stream_ids": [first],
                                            "skipped": [{"stream_id": first, "reason": "complete"}]}
    assert service.ledger.state(first)["next_slot"] == 1


@pytest.mark.parametrize("owner", ["executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup"])
def test_still_owned_terminal_configuration_skipped(task, owner):
    service, _, _, facade, execution, _, _ = task
    first, second = [item["stream_id"] for item in execution["streams"]]
    queued = facade.enqueue(execution["id"], first, service.test.budget)
    identifier = queued["streams"][0]["run_id"]
    service.manager.queue.get_nowait()
    service.store.update(identifier, status="cancelled")
    owners = getattr(service.manager, owner)
    if isinstance(owners, set):
        owners.add(identifier)
    else:
        owners[identifier] = object()
    try:
        response = post(task)
        assert response.status_code == 200, response.text
        assert response.json()["dispatch"] == {"queued_stream_ids": [second], "skipped_stream_ids": [first],
                                                "skipped": [{"stream_id": first, "reason": "cleanup"}]}
    finally:
        if isinstance(owners, set):
            owners.discard(identifier)
        else:
            del owners[identifier]


def test_safe_resume_keeps_consumption_and_old_candidate_limit(task):
    service, _, _, facade, execution, _, _ = task
    first = execution["streams"][0]["stream_id"]
    previous = {"candidate_budget": 8, "wall_seconds": 180, "candidate_wall_seconds": 60}
    queued = facade.enqueue(execution["id"], first, previous)
    identifier = queued["streams"][0]["run_id"]
    service.manager.queue.get_nowait()
    durable = ConfigurationBudget({"ledger_path": str(service.database), "stream_id": first,
        "plan_sha256": service._load(execution["id"])["plan_sha256"], "requested_slots": 1,
        "max_candidates": 8, "max_wall_seconds": 180, "candidate_wall_seconds": 60, "resume": False})
    reserved = durable.reserve()
    durable.settle(reserved, 12.5)
    before = durable.state()
    service.store.update(identifier, status="failed")
    service.store.delete(identifier)
    response = post(task, {"candidate_budget": 4, "wall_seconds": 240, "candidate_wall_seconds": 10})
    assert response.status_code == 200, response.text
    restored = run_rows(service)[1]
    assert restored["stream_id"] == first
    assert json.loads(restored["request"]) == {"candidate_budget": 8, "wall_seconds": 240, "candidate_wall_seconds": 60}
    assert service.store.get(restored["run_id"], private=True)["_robotwin_resume"]
    assert durable.state() == before
    last = service.store.get(run_rows(service)[2]["run_id"], private=True)
    assert not last["_robotwin_resume"] and last["_robotwin_budget"]["candidate_wall_seconds"] == 10


@pytest.mark.parametrize("halt", ["zero_action_limit", "seed_exhausted"])
def test_later_permanent_stop_rejects_whole_batch_before_enqueue(task, monkeypatch, halt):
    service, _, _, _, execution, _, _ = task
    state = service.ledger.state
    blocked = execution["streams"][1]["stream_id"]
    monkeypatch.setattr(service.ledger, "state", lambda identifier: {**state(identifier), **({"halt_reason": halt} if identifier == blocked else {})})
    response = post(task)
    assert response.status_code == 409 and halt in response.json()["detail"]
    assert run_rows(service) == [] and service.manager.queue.empty()


def test_stopped_cleanup_error_can_resume_even_when_slots_are_complete(task, monkeypatch):
    service, _, _, facade, execution, _, _ = task
    first = execution["streams"][0]["stream_id"]
    queued = facade.enqueue(execution["id"], first, service.test.budget)
    service.manager.queue.get_nowait()
    service.store.update(queued["streams"][0]["run_id"], status="failed")
    state = service.ledger.state
    monkeypatch.setattr(service.ledger, "state", lambda identifier: {**state(identifier),
        **({"next_slot": 1, "status": "halted", "halt_reason": "cleanup_error"} if identifier == first else {})})
    response = post(task)
    assert response.status_code == 200, response.text
    assert response.json()["dispatch"]["queued_stream_ids"] == [item["stream_id"] for item in execution["streams"]]
    assert service.store.get(run_rows(service)[1]["run_id"], private=True)["_robotwin_resume"]


@pytest.mark.parametrize("failure", ["identity", "deleted", "archived", "source_deleted", "stopping"])
def test_lifecycle_and_identity_gates_prevent_new_runs(task, monkeypatch, failure):
    service, lifecycle, plans, _, execution, _, _ = task
    if failure == "identity":
        monkeypatch.setattr(service, "_verify", lambda _: (_ for _ in ()).throw(HTTPException(409, "冻结身份失效")))
    elif failure == "deleted":
        lifecycle.delete("robotwin_execution", execution["id"])
    elif failure == "archived":
        plans.archive(execution["plan_id"])
    elif failure == "source_deleted":
        with lifecycle.plans.connection(write=True) as db:
            db.execute("INSERT INTO evaluation_deletions VALUES('plan',?,'test')", (execution["plan_id"],))
    else:
        service.manager.stop.set()
    response = post(task)
    assert response.status_code == 409
    assert run_rows(service) == [] and service.manager.queue.empty()


def test_single_transaction_rolls_back_all_run_history_and_logs(task):
    service, _, _, _, execution, _, _ = task
    failing = execution["streams"][1]["stream_id"]
    with service.store.db:
        service.store.db.execute("CREATE TRIGGER reject_second BEFORE INSERT ON robotwin_stream_runs WHEN NEW.stream_id='" + failing + "' BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END")
    response = post(task)
    assert response.status_code == 409
    for table in ("runs", "robotwin_stream_runs", "logs"):
        assert service.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert service.manager.queue.empty()


@pytest.mark.parametrize("damage", ["missing", "changed", "identity"])
def test_later_runtime_reference_failure_rejects_whole_batch(task, monkeypatch, damage):
    from local_platform import robotwin_task_dispatch
    service, _, _, _, execution, _, _ = task
    second = service._load(execution["id"])["streams"][1]
    path = Path(second["runtime_reference"]["path"])
    if damage == "missing":
        path.unlink()
    elif damage == "changed":
        path.write_text("{}")
    else:
        original = robotwin_task_dispatch.read_file
        monkeypatch.setattr(robotwin_task_dispatch, "read_file", lambda name, **kwargs:
                            {} if Path(name) == path else original(name, **kwargs))
    response = post(task)
    assert response.status_code == 409
    assert run_rows(service) == [] and service.manager.queue.empty()
    assert service.store.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_concurrent_task_requests_cannot_duplicate_streams(task):
    service, _, _, _, execution, _, dispatcher = task
    barrier = threading.Barrier(2)
    def execute():
        barrier.wait(timeout=3)
        return dispatcher.execute(execution["id"], service.test.budget)["dispatch"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(execute) for _ in range(2)]
        outcomes = [future.result(timeout=10) for future in futures]
    assert sorted(len(item["queued_stream_ids"]) for item in outcomes) == [0, 2]
    assert len(run_rows(service)) == service.manager.queue.qsize() == 2


def test_bad_budget_rejected_before_any_mutation(task):
    service, _, _, _, _, _, _ = task
    assert post(task, {"candidate_budget": 0}).status_code == 422
    assert run_rows(service) == []


def test_real_manager_dispatch_keeps_frozen_order_after_first_worker_failure(service, monkeypatch):
    from local_platform.server import Manager
    manager = Manager(service.manager.directory)
    manager.compute_lock.start()
    manager._started = True
    service.manager, service.store = manager, manager.store
    _, _, _, execution, _, dispatcher = bind(service)
    order, cleaned = [], []
    def execute(identifier):
        assert len(manager.execution_fds(identifier)) == 2
        stream = manager.store.get(identifier)["robotwin_stream_id"]
        order.append(stream)
        manager.store.update(identifier, status="running")
        if len(order) == 1:
            raise ValueError("synthetic first configuration failure")
        assert len(cleaned) == 1
        manager.store.update(identifier, status="succeeded")
    monkeypatch.setattr(service, "execute_environment", execute)
    monkeypatch.setattr(service, "assert_stopped", lambda identifier: cleaned.append(identifier))
    monkeypatch.setattr(manager, "policy_session", lambda *_: pytest.fail("Legacy policy path entered"))
    try:
        queued = dispatcher.execute(execution["id"], service.test.budget)["dispatch"]["queued_stream_ids"]
        manager.thread = threading.Thread(target=manager.dispatch, daemon=True)
        manager.thread.start()
        wait_for(lambda: len(cleaned) == 2 and not manager.executing)
        rows = run_rows(service)
        assert order == queued == [stream["stream_id"] for stream in execution["streams"]]
        assert [manager.store.get(row["run_id"])["status"] for row in rows] == ["failed", "succeeded"]
        assert not manager.execution_leases and not manager._pending_execution_cleanup
        assert manager.compute_lock.snapshot()["active"] == []
    finally:
        manager.close()
        manager.store.db.close()
        manager.models.db.close()


@pytest.mark.parametrize('change', ['cancel_other', 'cancel_target', 'delete', 'archive', 'stop'])
def test_slow_task_probe_releases_control_locks_and_rechecks_before_queue(task, monkeypatch, change):
    service, lifecycle, plans, facade, execution, _, dispatcher = task
    other = facade.create({**service.test.payload, 'name': 'other execution'})
    stream = other['streams'][0]['stream_id']
    facade.enqueue(other['id'], stream, service.test.budget)
    other_run = service.manager.queue.get_nowait()
    entered, release = threading.Event(), threading.Event()
    verify = service._verify
    def slow_verify(value):
        verify(value)
        entered.set()
        assert release.wait(5)
    monkeypatch.setattr(service, '_verify', slow_verify)
    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatch = pool.submit(dispatcher.execute, execution['id'], service.test.budget)
        try:
            assert entered.wait(2)
            pool.submit(facade.cancel, other['id'], stream).result(timeout=2)
            assert service.store.get(other_run)['status'] == 'cancelled'
            if change == 'cancel_target':
                pool.submit(facade.cancel, execution['id'], execution['streams'][0]['stream_id']).result(timeout=2)
            elif change == 'delete':
                pool.submit(lifecycle.delete, 'robotwin_execution', execution['id']).result(timeout=2)
            elif change == 'archive':
                pool.submit(plans.archive, execution['plan_id']).result(timeout=2)
            elif change == 'stop':
                service.manager.stop.set()
        finally:
            release.set()
        if change == 'cancel_other':
            assert len(dispatch.result(timeout=2)['dispatch']['queued_stream_ids']) == 2
        else:
            with pytest.raises(HTTPException) as error:
                dispatch.result(timeout=2)
            assert error.value.status_code == 409
            assert service.manager.queue.empty()
            assert len(run_rows(service)) == 1

    assert not lifecycle.preflights
