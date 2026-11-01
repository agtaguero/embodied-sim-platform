"""Display snapshots never trigger a native probe or authorize a run."""
from copy import deepcopy
import json
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from local_platform import runtimes, server


def benchmark(available=True):
    return {"id": "libero", "tasks": [{"id": "test-task", "available": available}],
            "backends": [{"id": "mujoco", "runtime_id": "libero", "available": available,
                          "reason": "" if available else "asset missing", "python": sys.executable,
                          "python_version": sys.version.split()[0], "versions": {"numpy": "fixture"}}],
            "policies": [{"id": "random"}]}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    state = {"time": 0., "native": 0, "metadata": 0, "invalidations": 0, "available": True}
    def native(config):
        state["native"] += 1
        return [benchmark(state["available"])]
    def metadata(config):
        state["metadata"] += 1
        return {"cpu_count": 4, "runtimes": [{"id": "libero", "python": "/known/python", "available": True}]}
    monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=lambda: state["time"]))
    monkeypatch.setattr(runtimes, "get_catalog", native)
    monkeypatch.setattr(runtimes, "display_catalog", lambda config: [benchmark(False)])
    monkeypatch.setattr(runtimes, "probe_system", metadata)
    monkeypatch.setattr(runtimes, "display_system", metadata)
    monkeypatch.setattr(runtimes, "invalidate_probe_cache", lambda: state.__setitem__("invalidations", state["invalidations"] + 1))
    def start_without_dispatch(self):
        # HTTP display fixtures own their root while leaving native dispatch disabled.
        self.compute_lock.start()
        self._started = True
    monkeypatch.setattr(server.Manager, "start", start_without_dispatch)
    return state, tmp_path


def test_cold_display_never_runs_native_and_never_claims_readiness(setup):
    state, tmp = setup
    manager = server.Manager(tmp)
    for moment in (0, 31, 301, 10000):
        state["time"] = moment
        catalog, system = manager.inspect_display()
        assert not catalog[0]["backends"][0]["available"]
        assert system["runtime_inspection"] == {"state": "unchecked", "checked_at": None, "stale": False,
                                                 "refreshing": False, "error": None}
    assert state["native"] == 0 and state["metadata"] == 1


def test_real_unchecked_catalog_uses_only_manifests_and_paths(monkeypatch):
    monkeypatch.setattr(runtimes.subprocess, "run", lambda *a, **k: pytest.fail("cold native/package subprocess"))
    monkeypatch.setattr(runtimes, "_inventory", lambda *a: pytest.fail("cold interpreter inventory"))
    monkeypatch.setattr(runtimes, "_benchmark_status", lambda *a: pytest.fail("cold renderer probe"))
    rows = runtimes.display_catalog({"runtimes": {"robotwin": {"python": "/configured/python"}}})
    assert len(rows) == 5 and all(not x["available_task_count"] for x in rows)
    assert all(not b["available"] and "尚未检查" in b["reason"] for x in rows for b in x["backends"])
    assert next(x for x in rows if x["id"] == "robotwin")["backends"][0]["python"] == "/configured/python"
    system = runtimes.display_system({"runtimes": {"robotwin": {"python": "/configured/python", "source_path": "/known/source"}}})
    assert system["validation_kind"] == "unchecked" and system["cpu_count"]
    assert next(x for x in system["runtimes"] if x["id"] == "robotwin")["source_path"] == "/known/source"
    assert all(not x["available"] for x in system["runtimes"])


def test_display_keeps_old_check_but_strict_inspection_expires(setup):
    state, tmp = setup
    manager = server.Manager(tmp)
    manager.inspect(refresh=True)
    state["time"] = 90
    state["available"] = False
    catalog, system = manager.inspect_display()
    assert catalog[0]["backends"][0]["available"] and system["runtime_inspection"]["stale"]
    assert system["runtime_inspection"]["checked_at"] and state["native"] == 1
    assert not manager.inspect()[0][0]["backends"][0]["available"]
    assert state["native"] == 2


def test_display_mutation_cannot_change_strict_cache(setup):
    _, tmp = setup
    manager = server.Manager(tmp)
    strict = manager.inspect()
    catalog, system = manager.inspect_display()
    catalog[0]["backends"][0]["available"] = False
    system["runtimes"][0]["python"] = "changed"
    assert manager.inspect() == strict
    assert manager.inspect()[0][0]["backends"][0]["available"]
    assert manager.inspect()[1]["runtimes"][0]["python"] == "/known/python"


@pytest.mark.parametrize("warm", [False, True])
def test_display_does_not_wait_for_running_native_inspection(setup, monkeypatch, warm):
    state, tmp = setup
    manager = server.Manager(tmp)
    if warm: manager.inspect()
    started, release, displayed = threading.Event(), threading.Event(), threading.Event()
    errors = []
    def native(config):
        started.set()
        assert release.wait(3)
        return [benchmark()]
    monkeypatch.setattr(runtimes, "get_catalog", native)
    def inspect():
        try: manager.inspect(refresh=True)
        except Exception as exc: errors.append(exc)
    thread = threading.Thread(target=inspect)
    thread.start()
    assert started.wait(1)
    result = []
    reader = threading.Thread(target=lambda: (result.append(manager.inspect_display()), displayed.set()))
    reader.start()
    try:
        assert displayed.wait(1), "display blocked behind native probe lock"
        assert result[0][1]["runtime_inspection"]["refreshing"]
        assert result[0][1]["runtime_inspection"]["state"] == ("checked" if warm else "unchecked")
    finally:
        release.set(); thread.join(3); reader.join(3)
    assert not errors and not thread.is_alive() and not reader.is_alive()


def test_failed_explicit_check_preserves_previous_timestamp_without_auto_retry(setup, monkeypatch):
    state, tmp = setup
    manager = server.Manager(tmp)
    timestamp = manager.inspect_display(refresh=True)[1]["runtime_inspection"]["checked_at"]
    calls = []
    def fail(config): calls.append(config); raise ValueError("renderer failed")
    monkeypatch.setattr(runtimes, "get_catalog", fail)
    with pytest.raises(ValueError, match="renderer failed"): manager.inspect_display(refresh=True)
    for _ in range(3):
        status = manager.inspect_display()[1]["runtime_inspection"]
        assert status["state"] == "error" and status["error"] == "renderer failed"
        assert status["checked_at"] == timestamp and not status["refreshing"]
    assert len(calls) == 1


def test_settings_change_during_native_check_cannot_publish_old_snapshot(setup, monkeypatch):
    _, tmp = setup
    manager = server.Manager(tmp)
    def native(config):
        (tmp / 'settings.json').write_text(json.dumps({"runtimes": {"libero": "new-path"}}))
        return [benchmark()]
    monkeypatch.setattr(runtimes, "get_catalog", native)
    with pytest.raises(HTTPException) as exc: manager.inspect(refresh=True)
    assert exc.value.status_code == 409
    assert manager.cached is None
    assert manager.inspect_display()[1]["runtime_inspection"]["state"] == "unchecked"


def test_prepare_uses_strict_cache_expiry_not_stale_display(setup, monkeypatch):
    state, tmp = setup
    manager = server.Manager(tmp)
    manager.inspect()
    state.update(time=100, available=False)
    assert manager.inspect_display()[0][0]["backends"][0]["available"]
    spec = server.RunCreate(benchmark_id="libero", task_id="test-task", backend_id="mujoco")
    with pytest.raises(HTTPException) as exc: manager.prepare(spec)
    assert exc.value.status_code == 409 and state["native"] == 2


def test_http_display_routes_do_not_probe_but_explicit_refresh_does(setup):
    state, tmp = setup
    with TestClient(server.create_app(tmp)) as client:
        for moment in (0, 35, 75):
            state["time"] = moment
            for route in ('/api/overview', '/api/benchmarks', '/api/system'):
                assert client.get(route).status_code == 200
        assert state["native"] == 0
        response = client.get('/api/system?refresh=true')
        assert response.status_code == 200 and response.json()['runtime_inspection']['state'] == 'checked'
        assert state["native"] == state["invalidations"] == 1
        state["time"] = 200
        assert client.get('/api/overview').json()['system']['runtime_inspection']['stale']
        assert state["native"] == 1
        client.get('/api/benchmarks?refresh=true')
        assert state["native"] == state["invalidations"] == 2


def test_settings_update_invalidates_display_without_running_probe(setup):
    state, tmp = setup
    with TestClient(server.create_app(tmp)) as client:
        client.get('/api/system?refresh=true')
        assert client.put('/api/settings', json={"runtimes": {"libero": {"python": sys.executable}}}).status_code == 200
        state["time"] = 31
        value = client.get('/api/overview').json()
        assert value['system']['runtime_inspection']['checked_at'] is None
        assert value['system']['runtime_inspection']['state'] == 'unchecked'
        assert state["native"] == 1


def test_settings_update_does_not_wait_for_probe_and_invalidates_even_identical_config(setup, monkeypatch):
    _, tmp = setup
    started, release = threading.Event(), threading.Event()
    errors = []
    def native(config):
        started.set()
        assert release.wait(3)
        return [benchmark()]
    monkeypatch.setattr(runtimes, "get_catalog", native)
    with TestClient(server.create_app(tmp)) as client:
        payload = {"runtimes": {}}
        assert client.put('/api/settings', json=payload).status_code == 200
        manager = client.app.state.manager
        def inspect():
            try: manager.inspect(refresh=True)
            except Exception as exc: errors.append(exc)
        thread = threading.Thread(target=inspect)
        thread.start()
        assert started.wait(1)
        try:
            assert client.put('/api/settings', json=payload).status_code == 200
            assert client.get('/api/system').json()['runtime_inspection']['checked_at'] is None
        finally:
            release.set(); thread.join(3)
        assert not thread.is_alive() and len(errors) == 1
        assert isinstance(errors[0], HTTPException) and errors[0].status_code == 409
        assert manager.cached is None


def test_compatibility_display_is_unchecked_but_post_plan_is_fresh(setup, monkeypatch):
    from local_platform import evaluation_plans
    state, tmp = setup
    monkeypatch.setattr(evaluation_plans, 'compatibility_item', lambda *a, **k: {
        'task_id': 'test-task', 'level': 'DIRECT', 'readiness': 'READY', 'runnable': True, 'reasons': [],
        'binding': {'sha256': 'old', 'runnable': True}})
    with TestClient(server.create_app(tmp)) as client:
        manager = client.app.state.manager
        monkeypatch.setattr(manager.models, 'model', lambda _: {'id': 'model', 'status': 'READY', 'model_kind': 'vision_language_action'})
        monkeypatch.setattr(manager.models, 'evaluation_binding', lambda *a: pytest.fail('unchecked display must not check model execution'))
        value = client.get('/api/models/model/compatibility?benchmark_id=libero').json()['items'][0]
        assert value['readiness'] == 'NEEDS_PROBE' and not value['runnable'] and not value['binding']['runnable']
        assert state['native'] == 0
        called = []
        def strict(*, refresh=False): called.append(refresh); raise HTTPException(409, 'strict plan checked')
        monkeypatch.setattr(manager, 'inspect', strict)
        response = client.post('/api/evaluation-plans', json={'model_id': 'model', 'benchmark_id': 'libero'})
        assert response.status_code == 409 and called == [True]
