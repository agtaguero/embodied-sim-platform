"""Isolated control-plane deletion; fabricated bindings, no engine/model runs."""
from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import mount_evaluation_lifecycle_api
from local_platform.protocol_plans import mount_protocol_plans_api


@pytest.fixture
def bound(libero_native_service_fixture):
    manager, facade, plan, _, _ = libero_native_service_fixture
    lifecycle, plans = facade.lifecycle, facade.plans
    app = FastAPI()
    mount_evaluation_lifecycle_api(app, lifecycle)
    mount_protocol_plans_api(app, plans)
    from local_platform.libero_execution.api import mount_libero_execution_api
    mount_libero_execution_api(app, facade)
    with TestClient(app) as client:
        yield lifecycle, plans, facade, facade.service, {"plan_id": plan["id"], "model_id": "model-A"}, {}, client


def enqueue(service, execution, budget):
    service.enqueue(execution["id"], execution["streams"][0]["stream_id"], budget)


def runs(service, identifier):
    table = service.kind.replace("_execution", "_stream_runs")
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
    for action in (lambda: service.enqueue(execution["id"], execution["streams"][0]["stream_id"], budget, resume=True),
                   lambda: service.create(payload, "saved-key")):
        with pytest.raises(HTTPException) as caught:
            action()
        assert caught.value.status_code == 409 and "删除" in caught.value.detail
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


def test_native_plan_options_filter_before_pagination(bound):
    lifecycle, plans, _, _, payload, _, client = bound
    source_id = payload["plan_id"]
    archived = plans.copy(source_id, "Archived LIBERO plan")
    plans.archive(archived["id"])
    deleted = plans.copy(source_id, "Deleted LIBERO plan")
    lifecycle.delete("plan", deleted["id"])
    other = plans.protocol("maniskill-visual-default.v1")
    plans.create({"name": "ManiSkill only", "selection": {"protocol_id": other["id"],
                  "expected_sha256": other["sha256"], "configuration_ids": ["PickCube-v1"]}})
    response = client.get("/api/libero-executions/options", params={"limit": 1})
    assert response.status_code == 200, response.text
    page = response.json()["plans"]
    assert page["total"] == 1
    assert [item["id"] for item in page["items"]] == [source_id]


def test_pagination_and_deleting_a_plan_with_a_frozen_task(bound):
    lifecycle, plans, service, original, payload, _, client = bound
    identifiers = []
    for number in range(4):
        plan = plans.copy(payload["plan_id"], f"page-{number}")
        identifiers.append(service.create({**payload, "plan_id": plan["id"]})["id"])
    ordered = service.list()["items"]
    removed = ordered[0]
    plan_url = "/api/protocol-plans/" + removed["plan_id"]
    plans.archive(removed["plan_id"])
    assert client.delete(plan_url).status_code == 200
    enqueue(service, service.get(removed["id"]), {})
    service.cancel(removed["id"])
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
def test_plan_and_task_set_deletion_is_readable_and_cannot_replay_keys(bound, kind, path):
    lifecycle, plans, _, _, payload, _, _ = bound
    old_plans = plans.service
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
