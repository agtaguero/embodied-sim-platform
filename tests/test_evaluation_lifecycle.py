"""Isolated control-plane deletion; fabricated bindings, no engine/model runs."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.protocol_plans import mount_protocol_plans_api
from test_protocol_execution_service import setup as protocol_setup
from test_robotwin_execution_service import service as robotwin_service
from test_robocasa_execution_service import service as robocasa_service
from test_composed_evaluations import setup as composed_setup


@pytest.fixture(params=["protocol", "robotwin", "robocasa"])
def bound(request):
    benchmark = request.param
    if benchmark == "protocol":
        original, manager, plans, _, payload, _, _ = request.getfixturevalue("protocol_setup")
        budget = None
    else:
        original = request.getfixturevalue(benchmark + "_service")
        manager, plans, payload, budget = original.manager, original.plans, original.test.payload, original.test.budget
    services = [original if benchmark == kind else None for kind in ("protocol", "robotwin", "robocasa")]
    lifecycle, plans, *facades = bind_evaluation_lifecycle(manager, plans, *services)
    facade = next(item for item in facades if item is not None)
    setattr(manager, benchmark + "_execution", facade)
    app = FastAPI()
    mount_evaluation_lifecycle_api(app, lifecycle)
    mount_protocol_plans_api(app, plans)
    if benchmark == "protocol":
        from local_platform.protocol_execution.api import mount_protocol_execution_api as mount
    elif benchmark == "robotwin":
        from local_platform.robotwin_execution.api import mount_robotwin_execution_api as mount
    else:
        from local_platform.robocasa_execution.api import mount_robocasa_execution_api as mount
    mount(app, facade)
    with TestClient(app) as client:
        yield lifecycle, plans, facade, original, deepcopy(payload), budget, client


def enqueue(service, execution, budget):
    if service.kind == "protocol_execution":
        service.execute(execution["id"])
    else:
        service.enqueue(execution["id"], execution["streams"][0]["stream_id"], budget)


def runs(service, identifier):
    table = "protocol_case_attempts" if service.kind == "protocol_execution" else service.kind.replace("_execution", "_stream_runs")
    return service.store.db.execute(f"SELECT run_id FROM {table} WHERE execution_id=?", (identifier,)).fetchall()


def ended(service, identifier):
    for row in runs(service, identifier):
        service.store.update(row[0], status="succeeded", finished_at="synthetic-end")


def test_delete_keeps_frozen_bytes_and_run_artifacts_but_blocks_all_mutations(bound):
    lifecycle, plans, service, original, payload, budget, client = bound
    execution = service.create(payload, "saved-key")
    enqueue(service, execution, budget)
    url = "/api/" + service.table.replace("_", "-") + "/" + execution["id"]
    assert client.delete(url).status_code == 409
    ended(service, execution["id"])
    run_ids = [row[0] for row in runs(service, execution["id"])]
    marker = service.manager.directory / "runs" / run_ids[0] / "retained.txt"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("historical evidence")
    before = tuple(service.store.db.execute(f"SELECT document,sha256 FROM {service.table} WHERE id=?", (execution["id"],)).fetchone())
    response = client.delete(url)
    assert response.status_code == 200, response.text
    assert response.json()["retained_runs"]
    assert client.delete(url).json() == response.json()
    historical = client.get(url).json()
    assert historical["deleted"] and historical["deleted_at"] == response.json()["deleted_at"]
    assert not historical["can_resume"] and not historical["can_execute"]
    assert all(not stream["can_resume"] and not stream["can_execute"] for stream in historical.get("streams", []))
    assert marker.read_text() == "historical evidence"
    assert all(service.store.get(identifier)["status"] == "succeeded" for identifier in run_ids)
    assert before == tuple(service.store.db.execute(f"SELECT document,sha256 FROM {service.table} WHERE id=?", (execution["id"],)).fetchone())
    assert original._load(execution["id"])  # Media/ledger readers still have their binding.
    assert service.list()["total"] == 0
    if service.kind == "protocol_execution":
        assert len(service.cases(execution["id"])["items"]) == len(run_ids)
        assert service.options(payload["plan_id"])["executions"] == []
        actions = [lambda: service.execute(execution["id"]), lambda: service.resume(execution["id"])]
    else:
        actions = [lambda: service.enqueue(execution["id"], execution["streams"][0]["stream_id"], budget, resume=True)]
    for action in actions + [lambda: service.create(payload, "saved-key")]:
        with pytest.raises(HTTPException) as caught:
            action()
        assert caught.value.status_code == 409 and "删除" in caught.value.detail
    if service.kind == "protocol_execution":
        with pytest.raises(HTTPException, match="相同配置任务已删除"):
            service.create(payload, "new-key")
        assert service.store.db.execute("SELECT 1 FROM protocol_execution_keys WHERE key='new-key'").fetchone() is None
    else:
        assert service.create(payload, "new-key")["id"] != execution["id"]


@pytest.mark.parametrize("owner", ["executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup"])
def test_terminal_status_does_not_bypass_active_process_or_cleanup(bound, owner):
    lifecycle, _, service, _, payload, budget, _ = bound
    execution = service.create(payload)
    enqueue(service, execution, budget)
    ended(service, execution["id"])
    identifier = runs(service, execution["id"])[0][0]
    owners = getattr(service.manager, owner)
    if isinstance(owners, set):
        owners.add(identifier)
    else:
        owners[identifier] = object()
    try:
        with pytest.raises(HTTPException) as error:
            lifecycle.delete(service.kind, execution["id"])
        assert error.value.status_code == 409
        assert not service.get(execution["id"])["deleted"]
    finally:
        if isinstance(owners, set):
            owners.discard(identifier)
        else:
            del owners[identifier]


def test_sql_pagination_and_plan_dependency_guard(bound):
    lifecycle, plans, service, original, payload, _, client = bound
    identifiers = []
    for number in range(4):
        plan = plans.copy(payload["plan_id"], f"page-{number}")
        identifiers.append(service.create({**payload, "plan_id": plan["id"]})["id"])
    ordered = service.list()["items"]
    removed = ordered[0]
    plan_url = "/api/protocol-plans/" + removed["plan_id"]
    error = client.delete(plan_url)
    assert error.status_code == 409 and removed["id"] in error.json()["detail"]
    lifecycle.delete(service.kind, removed["id"])
    assert service.list(offset=0, limit=1)["items"][0]["id"] == ordered[1]["id"]
    assert service.list(offset=2, limit=1)["items"][0]["id"] == ordered[3]["id"]
    assert service.list(offset=3, limit=1) == {"items": [], "total": 3, "offset": 3, "limit": 1}
    assert client.delete(plan_url).status_code == 200
    assert plans.get(removed["plan_id"])["deleted"]
    assert service.get(removed["id"])["deleted"]
    assert all(item["id"] != removed["plan_id"] for item in plans.list()["items"])
    assert plans.list(limit=1)["total"] == 4  # Four copies + fixture source, one deleted.
    assert original.plans is plans
    with pytest.raises(HTTPException, match="删除"):
        service.create({**payload, "plan_id": removed["plan_id"]})
    with pytest.raises(HTTPException, match="删除"):
        service.preview({**payload, "plan_id": removed["plan_id"]})
    for collection in (plans, service):
        with pytest.raises(HTTPException) as error:
            collection.list(offset=2**70)
        assert error.value.status_code == 422


@pytest.mark.parametrize("kind,path", [("plan", "protocol-plans"), ("task_set", "protocol-task-sets")])
def test_plan_and_task_set_deletion_is_readable_and_cannot_replay_keys(protocol_setup, kind, path):
    original, manager, old_plans, _, payload, _, _ = protocol_setup
    lifecycle, plans, _, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    selection = plans.get(payload["plan_id"])["selection"]
    spec = {"name": "delete-only", "selection": selection}
    record = plans.create(spec, "create-key", kind=kind)
    copy = plans.copy(record["id"], "copy", "copy-key", kind=kind)
    before = old_plans.get(record["id"], kind=kind, full=True)
    app = FastAPI()
    mount_protocol_plans_api(app, plans)
    mount_evaluation_lifecycle_api(app, lifecycle)
    with TestClient(app) as client:
        assert client.delete(f"/api/{path}/absent").status_code == 404
        assert client.delete(f"/api/{path}/{copy['id']}").status_code == 200
        with pytest.raises(HTTPException, match="删除"):
            plans.copy(record["id"], "copy", "copy-key", kind=kind)
        assert client.delete(f"/api/{path}/{record['id']}").status_code == 200
        assert old_plans.get(record["id"], kind=kind, full=True) == before
        assert client.get(f"/api/{path}/{record['id']}/cases").status_code == 200
        assert client.get(f"/api/{path}/{record['id']}/export").status_code == 200
        for action in (lambda: plans.create(spec, "create-key", kind=kind),
                       lambda: plans.copy(record["id"], "another", kind=kind),
                       lambda: plans.archive(record["id"], False, kind=kind),
                       lambda: plans.create({**spec, "source": {"kind": kind, "id": record["id"], "plan_sha256": record["plan"]["sha256"]}})):
            with pytest.raises(HTTPException, match="删除"):
                action()
        assert not any(item["deleted"] for item in plans.list(kind=kind)["items"])


def test_competing_enqueue_and_delete_are_serialized(bound):
    lifecycle, _, service, _, payload, budget, _ = bound
    execution = service.create(payload)
    barrier = threading.Barrier(2)
    def action(delete):
        barrier.wait(timeout=3)
        try:
            return lifecycle.delete(service.kind, execution["id"]) if delete else enqueue(service, execution, budget)
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(action, delete) for delete in (False, True)]
        results = [future.result(timeout=15) for future in futures]
    assert results.count(409) == 1
    if service.get(execution["id"])["deleted"]:
        assert not runs(service, execution["id"])
    else:
        assert runs(service, execution["id"])


def test_composed_dependencies_remain_visible_and_deleted_sources_cannot_create_new_batch(composed_setup):
    composed, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, service, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    composed.plans, composed.executions = plans, service
    composed = lifecycle.bind_composed(composed)
    definition = composed.create(payload)
    source = payload["members"][0]["plan_id"]
    with pytest.raises(HTTPException) as caught:
        lifecycle.delete("plan", source)
    assert definition["id"] in caught.value.detail and "组合方案" in caught.value.detail
    composed.archive(definition["id"])
    lifecycle.delete("plan", source)
    assert composed.get(definition["id"])["archived"]
    for action in (lambda: composed.create(payload), lambda: composed.create_run(definition["id"]),
                   lambda: composed.copy(definition["id"], {"name": "copy"}),
                   lambda: composed.archive(definition["id"], False)):
        with pytest.raises(HTTPException, match="删除"):
            action()
    assert composed.list_runs()["total"] == 0


def test_slow_preview_does_not_hold_cancellation_lock(bound, monkeypatch):
    lifecycle, _, facade, original, payload, budget, _ = bound
    execution = facade.create(payload)
    enqueue(facade, execution, budget)
    entered, release = threading.Event(), threading.Event()
    def slow_preview(_):
        entered.set()
        assert release.wait(5)
        return {'fixture': True}
    monkeypatch.setattr(original, 'preview', slow_preview)
    with ThreadPoolExecutor(max_workers=2) as pool:
        preview = pool.submit(facade.preview, payload)
        try:
            assert entered.wait(2)
            args = (execution['id'],) if budget is None else (execution['id'], execution['streams'][0]['stream_id'])
            pool.submit(facade.cancel, *args).result(timeout=2)
            assert all(original.store.get(row[0])['status'] == 'cancelled' for row in runs(facade, execution['id']))
        finally:
            release.set()
        assert preview.result(timeout=2) == {'fixture': True}


@pytest.mark.parametrize("operation", ["preview", "create", "copy"])
def test_composed_slow_preview_releases_outer_lifecycle_lock(composed_setup, monkeypatch, operation):
    raw, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, executions, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    raw.plans, raw.executions = plans, executions
    composed = lifecycle.bind_composed(raw)
    definition = composed.create(payload)
    run = composed.create_run(definition["id"])
    composed.execute(run["id"])
    entered, release = threading.Event(), threading.Event()
    build = raw._build

    def slow(body):
        result = build(body)
        entered.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(raw, "_build", slow)
    args = (definition["id"], payload) if operation == "copy" else (payload,)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(getattr(composed, operation), *args)
        try:
            assert entered.wait(5)
            cancelled = pool.submit(composed.cancel, run["id"]).result(timeout=3)
            assert cancelled["status"] == "cancelled"
        finally:
            release.set()
        pending.result(timeout=5)


@pytest.mark.parametrize("operation", ["preview", "create", "copy"])
def test_composed_late_preview_cannot_revive_deleted_source(composed_setup, monkeypatch, operation):
    raw, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, executions, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    raw.plans, raw.executions = plans, executions
    composed = lifecycle.bind_composed(raw)
    definition = composed.create(payload)
    composed.archive(definition["id"])
    entered, release = threading.Event(), threading.Event()
    build = raw._build

    def slow(body):
        result = build(body)
        entered.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(raw, "_build", slow)
    args = (definition["id"], payload) if operation == "copy" else (payload,)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(getattr(composed, operation), *args)
        try:
            assert entered.wait(5)
            pool.submit(lifecycle.delete, "plan", payload["members"][0]["plan_id"]).result(timeout=3)
        finally:
            release.set()
        with pytest.raises(HTTPException, match="删除"):
            pending.result(timeout=5)
    assert raw.list()["total"] == 1


@pytest.mark.parametrize("interruption", ["cancel_parent", "cancel_child", "archive", "cancel_other"])
def test_composed_native_preflight_does_not_block_stop_or_revive_cancelled_work(composed_setup, monkeypatch, interruption):
    raw, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, executions, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    raw.plans, raw.executions = plans, executions
    composed = lifecycle.bind_composed(raw)
    definition = composed.create(payload)
    run = composed.create_run(definition["id"])
    other = composed.create_run(definition["id"], "other") if interruption == "cancel_other" else None
    entered, release = threading.Event(), threading.Event()
    verify, calls = original._verify, []

    def slow(value):
        calls.append(value["id"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return verify(value)

    monkeypatch.setattr(original, "_verify", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(composed.execute, run["id"])
        try:
            assert entered.wait(5)
            if interruption == "cancel_child":
                stop = pool.submit(executions.cancel, run["members"][0]["execution_id"])
            elif interruption == "archive":
                stop = pool.submit(composed.archive, definition["id"])
            else:
                stop = pool.submit(composed.cancel, (other or run)["id"])
            stop.result(timeout=3)
        finally:
            release.set()
        if interruption == "cancel_other":
            pending.result(timeout=5)
            assert manager.queue.qsize() == 4
            assert len(calls) == 2, "Enqueue must reuse each member's completed native verification"
        else:
            with pytest.raises(HTTPException, match="预检期间"):
                pending.result(timeout=5)
            assert manager.queue.qsize() == 0
    assert not lifecycle.preflights
    if interruption == "cancel_parent":
        assert composed.get_run(run["id"])["status"] == "cancelled"


@pytest.mark.parametrize("cancel_other", [False, True])
def test_composed_binding_creation_keeps_stop_responsive(composed_setup, monkeypatch, cancel_other):
    raw, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, executions, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    raw.plans, raw.executions = plans, executions
    composed = lifecycle.bind_composed(raw)
    definition = composed.create(payload)
    other = composed.create_run(definition["id"], "other") if cancel_other else None
    entered, release = threading.Event(), threading.Event()
    build, calls = original._build, []

    def slow(body):
        calls.append(body["model_id"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return build(body)

    monkeypatch.setattr(original, "_build", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(composed.create_run, definition["id"], "slow-create")
        try:
            assert entered.wait(5)
            created = next(item for item in composed.list_runs()["items"] if other is None or item["id"] != other["id"])
            stopped = pool.submit(composed.cancel, (other or created)["id"]).result(timeout=3)
            assert stopped["status"] == "cancelled"
        finally:
            release.set()
        result = pending.result(timeout=5)
    assert manager.queue.qsize() == 0
    if cancel_other:
        assert result["creation_complete"] and not result["cancel_requested"]
    else:
        assert result["cancel_requested"] and not result["creation_complete"]
        assert result["members"][0]["execution_id"] and result["members"][1]["execution_id"] is None
        assert calls == ["version-one"]
        # An explicit resume repairs the remaining binding and dispatches once.
        resumed = composed.resume(result["id"])
        assert resumed["creation_complete"] and manager.queue.qsize() == 4


def test_concurrent_composed_binding_creators_preserve_one_keyed_child(composed_setup, monkeypatch):
    raw, manager, old_plans, original, payload, _ = composed_setup
    lifecycle, plans, executions, _, _ = bind_evaluation_lifecycle(manager, old_plans, original, None, None)
    raw.plans, raw.executions = plans, executions
    composed = lifecycle.bind_composed(raw)
    definition = composed.create(payload)
    entered, release = threading.Event(), threading.Event()
    build, calls = original._build, []

    def slow(body):
        calls.append(body["model_id"])
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return build(body)

    monkeypatch.setattr(original, "_build", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(composed.create_run, definition["id"], "same-creation")
        try:
            assert entered.wait(5)
            second = pool.submit(composed.create_run, definition["id"], "same-creation").result(timeout=5)
        finally:
            release.set()
        recovered = first.result(timeout=5)
    assert recovered["id"] == second["id"] and recovered["creation_complete"]
    assert executions.list()["total"] == 2 and plans.list()["total"] == 2
    assert [member["execution_id"] for member in recovered["members"]] == [member["execution_id"] for member in second["members"]]


def test_preview_rechecks_deleted_plan_after_slow_probe(bound, monkeypatch):
    lifecycle, _, facade, original, payload, _, _ = bound
    entered, release = threading.Event(), threading.Event()
    def slow_preview(_):
        entered.set()
        assert release.wait(5)
        return {'fixture': True}
    monkeypatch.setattr(original, 'preview', slow_preview)
    with ThreadPoolExecutor(max_workers=2) as pool:
        preview = pool.submit(facade.preview, payload)
        try:
            assert entered.wait(2)
            pool.submit(lifecycle.delete, 'plan', payload['plan_id']).result(timeout=2)
        finally:
            release.set()
        with pytest.raises(HTTPException, match='删除'):
            preview.result(timeout=2)


@pytest.mark.parametrize('change', ['cancel_other', 'delete', 'archive'])
def test_creation_probe_does_not_block_cancel_and_rechecks_source(bound, monkeypatch, change):
    lifecycle, plans, facade, original, payload, budget, _ = bound
    existing = facade.create(payload, 'existing')
    enqueue(facade, existing, budget)
    copied = plans.copy(payload['plan_id'], 'new source')
    request = {**payload, 'plan_id': copied['id']}
    entered, release = threading.Event(), threading.Event()
    build = original._build
    def slow_build(value):
        prepared = build(value)
        entered.set()
        assert release.wait(5)
        return prepared
    monkeypatch.setattr(original, '_build', slow_build)
    with ThreadPoolExecutor(max_workers=2) as pool:
        created = pool.submit(facade.create, request, 'new')
        try:
            assert entered.wait(2)
            args = (existing['id'],) if budget is None else (existing['id'], existing['streams'][0]['stream_id'])
            pool.submit(facade.cancel, *args).result(timeout=2)
            assert all(original.store.get(row[0])['status'] == 'cancelled' for row in runs(facade, existing['id']))
            if change == 'delete':
                pool.submit(lifecycle.delete, 'plan', copied['id']).result(timeout=2)
            elif change == 'archive':
                pool.submit(plans.archive, copied['id']).result(timeout=2)
        finally:
            release.set()
        if change == 'cancel_other':
            assert created.result(timeout=2)['plan_id'] == copied['id']
        else:
            with pytest.raises(HTTPException) as error:
                created.result(timeout=2)
            assert error.value.status_code == 409
            assert original.store.db.execute(f'SELECT COUNT(*) FROM {facade.table}').fetchone()[0] == 1


def test_creation_key_replay_does_not_repeat_native_probe(bound, monkeypatch):
    _, _, facade, original, payload, _, _ = bound
    existing = facade.create(payload, 'replay')
    monkeypatch.setattr(original, '_build', lambda _: pytest.fail('Replayed key repeated native probe'))
    assert facade.create(payload, 'replay')['id'] == existing['id']


@pytest.mark.parametrize('change', ['cancel_other', 'cancel_target', 'delete', 'archive', 'stop'])
def test_dispatch_probe_allows_other_cancellation_and_fences_late_commit(bound, monkeypatch, change):
    lifecycle, plans, facade, original, payload, budget, _ = bound
    existing = facade.create(payload)
    enqueue(facade, existing, budget)
    copied = plans.copy(payload['plan_id'], 'next source')
    target = facade.create({**payload, 'plan_id': copied['id']})
    entered, release = threading.Event(), threading.Event()
    verify = original._verify
    calls = []
    def slow_verify(value):
        calls.append(value['id'])
        result = verify(value)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(original, '_verify', slow_verify)
    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatched = pool.submit(enqueue, facade, target, budget)
        try:
            assert entered.wait(2)
            args = (existing['id'],) if budget is None else (existing['id'], existing['streams'][0]['stream_id'])
            pool.submit(facade.cancel, *args).result(timeout=2)
            assert all(original.store.get(row[0])['status'] == 'cancelled' for row in runs(facade, existing['id']))
            if change == 'cancel_target':
                target_args = (target['id'],) if budget is None else (target['id'], target['streams'][0]['stream_id'])
                pool.submit(facade.cancel, *target_args).result(timeout=2)
            elif change == 'delete':
                pool.submit(lifecycle.delete, facade.kind, target['id']).result(timeout=2)
            elif change == 'archive':
                pool.submit(plans.archive, copied['id']).result(timeout=2)
            elif change == 'stop':
                original.manager.stop.set()
        finally:
            release.set()
        if change == 'cancel_other':
            dispatched.result(timeout=2)
            assert runs(facade, target['id'])
        else:
            with pytest.raises(HTTPException) as error:
                dispatched.result(timeout=2)
            assert error.value.status_code == 409
            assert not runs(facade, target['id'])
        assert calls == [target['id']]

    assert not lifecycle.preflights
