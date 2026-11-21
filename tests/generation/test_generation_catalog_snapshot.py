"""Fast presentation cannot replace current generation admission checks."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace
import sys
import threading
import time

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.generation import catalog
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation.catalog_snapshot import CatalogSnapshot
from local_platform.generation_control.service import GenerationService


def test_partial_quantity_survives_public_projection_without_private_evidence():
    from local_platform.generation.catalog_snapshot import public_catalog
    from local_platform.generation_control.display import projection
    value = {'items': [{'id': 'partial', 'available': True, 'validation_status': 'validated_partial',
        'validation_accepted_episodes': 6, 'validation_target_episodes': 10,
        'validation_quantity_shortfall': True, 'validation_note': '已验证6条成功轨迹，未达到10条目标；已按部分成功准入。',
        'validation_evidence': {'quantity_shortfall': {'actual': 6, 'target': 10, 'reason': 'candidate_budget'}}}], 'coverage': []}
    public = public_catalog(value)
    assert projection(value)['items'] == public['items']
    item = public['items'][0]
    assert item['validation_quantity_shortfall'] is True and item['validation_accepted_episodes'] == 6
    assert item['validation_target_episodes'] == 10 and item['validation_status'] == 'validated_partial'
    assert 'validation_evidence' not in item and all(not isinstance(v, (dict, list)) for v in item.values())


def value(name="recipe"):
    return {"items": [{"id": name, "available": True, "execution": {"private": "large-index"},
                       "validation_evidence": {"large": [1, 2, 3]}}],
            "coverage": [{"benchmark_id": "unit", "validated_script_tasks": 1}]}


def settled(snapshot):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = snapshot.read()
        if not result["catalog_status"]["refreshing"]:
            return result
        time.sleep(.005)
    raise AssertionError("Background fixture did not complete")


def test_slow_first_loader_is_nonblocking_and_concurrent_refresh_is_singleflight():
    entered, release = threading.Event(), threading.Event()
    calls = []
    def loader():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return value()
    snapshot = CatalogSnapshot(loader)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            first = pool.submit(snapshot.read).result(timeout=1)
            assert first["items"] == []
            assert first["catalog_status"] == {"state": "loading", "refreshing": True,
                                                "checked_at": None, "error": None, "stale": True, "verification_scope": "DISPLAY_SNAPSHOT"}
            assert entered.wait(1)
            futures = [pool.submit(snapshot.read, refresh=True) for _ in range(20)]
            assert all(f.result(timeout=1)["catalog_status"]["refreshing"] for f in futures)
            assert calls == [1]
    finally:
        release.set()
    ready = settled(snapshot)
    assert ready["catalog_status"]["state"] == "ready"
    assert ready["catalog_status"]["checked_at"]
    assert ready["items"] == [{"id": "recipe", "available": True}]
    ready["items"][0]["available"] = False
    ready["coverage"].clear()
    assert snapshot.read()["items"][0]["available"]
    assert snapshot.read()["coverage"]
    assert calls == [1]
    snapshot.close()


def test_ttl_marks_stale_without_restarting_full_scan():
    clock = [0.]
    release, entered = threading.Event(), threading.Event()
    calls = []
    def loader():
        calls.append(clock[0])
        entered.set()
        assert release.wait(5)
        return value()
    snapshot = CatalogSnapshot(loader, ttl_seconds=60, clock=lambda: clock[0])
    try:
        snapshot.read()
        assert entered.wait(1)
        clock[0] = 120.  # A very slow initial scan exceeds the TTL.
    finally:
        release.set()
    assert settled(snapshot)["catalog_status"]["state"] == "ready"
    for moment in (120., 150., 179.99):
        clock[0] = moment
        assert not snapshot.read()["catalog_status"]["refreshing"]
    assert len(calls) == 1
    clock[0] = 180.
    status = snapshot.read()["catalog_status"]
    assert status["stale"] and not status["refreshing"]
    assert len(calls) == 1
    snapshot.read(refresh=True)
    settled(snapshot)
    assert len(calls) == 2
    snapshot.close()


def test_failed_refresh_keeps_previous_snapshot_and_waits_for_explicit_retry():
    mode = ["old"]
    calls = []
    def loader():
        calls.append(mode[0])
        if mode[0] == "error":
            raise ValueError("assets unavailable")
        return value(mode[0])
    snapshot = CatalogSnapshot(loader)
    old = settled(snapshot)
    mode[0] = "error"
    snapshot.read(refresh=True)
    failed = settled(snapshot)
    assert failed["items"] == old["items"]
    assert failed["catalog_status"]["checked_at"] == old["catalog_status"]["checked_at"]
    assert failed["catalog_status"]["state"] == "error"
    assert failed["catalog_status"]["error"] == "assets unavailable"
    for _ in range(10): snapshot.read()
    assert calls == ["old", "error"]
    mode[0] = "new"
    snapshot.read(refresh=True)
    recovered = settled(snapshot)
    assert recovered["items"][0]["id"] == "new"
    assert recovered["catalog_status"]["error"] is None
    snapshot.close()


def test_slow_refresh_returns_old_ready_snapshot_until_replacement():
    release, entered = threading.Event(), threading.Event()
    calls = []
    def loader():
        calls.append(1)
        if len(calls) == 1:
            return value("old")
        entered.set()
        assert release.wait(5)
        return value("new")
    snapshot = CatalogSnapshot(loader)
    old = settled(snapshot)
    try:
        pending = snapshot.read(refresh=True)
        assert entered.wait(1)
        assert pending["items"] == old["items"]
        assert pending["catalog_status"]["state"] == "ready"
        assert pending["catalog_status"]["refreshing"]
        assert pending["catalog_status"]["checked_at"] == old["catalog_status"]["checked_at"]
    finally:
        release.set()
    assert settled(snapshot)["items"][0]["id"] == "new"
    snapshot.close()


def test_error_without_snapshot_requires_explicit_retry():
    clock = [0.]
    calls = []
    def loader():
        calls.append(1)
        raise OSError("missing source")
    snapshot = CatalogSnapshot(loader, clock=lambda: clock[0])
    failed = settled(snapshot)
    assert failed["items"] == [] and failed["catalog_status"]["state"] == "error"
    assert failed["catalog_status"]["checked_at"] is None
    clock[0] = 59.
    snapshot.read()
    assert len(calls) == 1
    clock[0] = 60.
    snapshot.read()
    assert len(calls) == 1
    snapshot.read(refresh=True)
    settled(snapshot)
    assert len(calls) == 2
    snapshot.close()


def test_close_does_not_start_reads_or_publish_inflight_results():
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def loader():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        finished.set()
        return value()
    snapshot = CatalogSnapshot(loader)
    try:
        snapshot.read()
        assert entered.wait(1)
        snapshot.close()
        assert snapshot.read(refresh=True)["catalog_status"]["state"] == "error"
    finally:
        release.set()
    assert finished.wait(1)
    assert snapshot.read(refresh=True)["items"] == []
    assert calls == [1]
    unopened = CatalogSnapshot(lambda: pytest.fail("Closed loader ran"))
    unopened.close()
    assert unopened.read(refresh=True)["catalog_status"]["refreshing"] is False


def service_fixture(tmp_path, execution_capacity, *, resolver=None):
    recipe = {"id": "unit-script", "benchmark_id": "unit", "task_id": "unit-task", "backend_id": "unit",
              "method": "SCRIPT_PLANNER", "provider": "test_provider", "release": "test.v1", "available": True,
              "robot_id": "unit", "control_mode": "joint_position", "identity_sha256": "identity-one",
              "execution": {"python": sys.executable}}
    recipes, calls = [recipe], []
    def strict():
        calls.append(1)
        return {"items": deepcopy(recipes), "coverage": []}
    manager = SimpleNamespace(directory=tmp_path, compute_lock=execution_capacity, terminate=lambda process: None)
    return GenerationService(manager, strict, recipe_resolver=resolver), recipes, calls


def test_default_http_stays_strict_and_background_projection_is_opt_in(tmp_path, execution_capacity):
    service, recipes, calls = service_fixture(tmp_path, execution_capacity)
    app = FastAPI()
    mount_generation_api(app, service)
    try:
        with TestClient(app) as client:
            strict = client.get("/api/generation-recipes").json()
            assert strict["items"][0]["execution"]
            assert "catalog_status" not in strict and calls == [1]
            first = client.get("/api/generation-recipes?background=true").json()
            assert first["catalog_status"]["state"] in {"loading", "ready"}
            ready = settled(service._catalog_snapshot)
            assert "execution" not in ready["items"][0]
            path = "/api/generation-recipes?background=true"
            checked = client.get(path).json()
            repeat = client.get(path, params={"background": True, "known_revision": checked["catalog_revision"]}).json()
            assert repeat == {"catalog_status": checked["catalog_status"],
                              "catalog_revision": checked["catalog_revision"], "unchanged": True}
            recipes[0]["identity_sha256"] = "new"
            again = client.get("/api/generation-recipes").json()
            assert again["items"][0]["identity_sha256"] == "new"
            assert ready["items"][0]["identity_sha256"] == "identity-one"
    finally:
        service.close()


@pytest.mark.parametrize("selected", [False, True])
def test_plan_and_submit_ignore_stale_available_snapshot(tmp_path, selected, execution_capacity):
    service, recipes, full_calls = service_fixture(tmp_path, execution_capacity)
    selected_calls = []
    if selected:
        def resolve(recipe_id):
            selected_calls.append(recipe_id)
            return deepcopy(recipes[0]) if recipe_id == recipes[0]["id"] else None
        service.recipe_resolver = resolve
    try:
        settled(service._catalog_snapshot)
        assert len(full_calls) == 1
        service._catalog_snapshot.read = lambda **kwargs: pytest.fail("Execution read presentation cache")
        recipes[0].update(available=False, reason="Changed source bytes")
        blocked = service.create_plan({"recipe_id": "unit-script"})
        assert blocked["status"] == "BLOCKED"
        recipes[0]["available"] = True
        ready = service.create_plan({"recipe_id": "unit-script"})
        assert ready["status"] == "READY"
        recipes[0]["identity_sha256"] = "changed-after-plan"
        with pytest.raises(HTTPException) as error:
            service.submit(ready["id"])
        assert error.value.status_code == 409
        assert service.list_jobs()["items"] == []
        if selected:
            assert selected_calls == ["unit-script"] * 3
            assert len(full_calls) == 1
        else:
            assert len(full_calls) == 4
    finally:
        service.close()


def test_selected_resolver_forces_fresh_subset_and_only_maps_unknown_id(monkeypatch):
    calls = []
    def strict(config, **kwargs):
        calls.append((config, kwargs))
        return value("selected")
    monkeypatch.setattr(catalog, "get_catalog", strict)
    assert catalog.resolve_recipe({"runtime": "fixed"}, "selected")["id"] == "selected"
    assert calls == [({"runtime": "fixed"}, {"refresh": True, "recipe_ids": ["selected"], "data_root": None})]
    def fail(config, **kwargs): raise ValueError("Unknown generation recipe: missing")
    monkeypatch.setattr(catalog, "get_catalog", fail)
    assert catalog.resolve_recipe({}, "missing") is None
    def unsafe(config, **kwargs): raise ValueError("source checksum differs")
    monkeypatch.setattr(catalog, "get_catalog", unsafe)
    with pytest.raises(ValueError, match="source checksum"):
        catalog.resolve_recipe({}, "selected")
