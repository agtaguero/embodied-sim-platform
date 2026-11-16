"""Retired launch paths cannot schedule work or erase pending historical data."""
from local_platform.app import factory as app_factory
from local_platform.runs import manager as run_manager
from local_platform.runs import codec as run_codec
import json

import pytest

from local_platform import runtimes
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def client(tmp_path, monkeypatch):
    def start_without_dispatch(manager):
        manager.compute_lock.start()
        manager._started = True

    monkeypatch.setattr(run_manager.Manager, "start", start_without_dispatch)
    monkeypatch.setattr(runtimes, "get_catalog", lambda config: [])
    monkeypatch.setattr(runtimes, "probe_system", lambda config: {})
    with authenticated_client(app_factory.create_app(tmp_path)) as value:
        yield value


def test_retired_routes_cannot_launch_and_leave_history_intact(client, monkeypatch):
    manager = client.app.state.manager
    payload = json.dumps({"id": "old-plan", "_members": [{"model_id": "old-model"}]})
    with manager.store.lock, manager.store.db:
        manager.store.db.execute("INSERT INTO evaluation_plans VALUES(?,?,?,?,?)",
                                 ("old-plan", run_codec.now(), payload, None, "old-request"))
    monkeypatch.setattr(manager, "submit", lambda *a, **k: pytest.fail("Retired path scheduled work"))
    monkeypatch.setattr(manager.models, "model", lambda *a: pytest.fail("Retired path probed a model"))
    routes = [
        ("POST", "/api/evaluations"),
        ("POST", "/api/evaluation-plans"),
        ("POST", "/api/evaluation-plans/old-plan/runs"),
        ("GET", "/api/evaluation-plans/old-plan"),
        ("GET", "/api/evaluation-batches"),
        ("GET", "/api/evaluation-batches/old-batch"),
        ("POST", "/api/evaluation-batches/old-batch/cancel"),
        ("GET", "/api/models/old-model/compatibility?benchmark_id=robotwin"),
        ("GET", "/api/algorithms"),
    ]
    schema = client.get("/openapi.json").json()["paths"]
    for method, route in routes:
        assert route.split("?")[0] not in schema
        assert client.request(method, route, json={"model_id": "old-model"}).status_code in {404, 405}
    assert manager.store.db.execute("SELECT payload FROM evaluation_plans WHERE id='old-plan'").fetchone()[0] == payload
    assert manager.queue.empty()
    assert manager.store.list() == []


@pytest.mark.parametrize("fields", [
    {"model_id": "old-model"}, {"purpose": "model_evaluation"}, {"policy_id": "registered_model"},
])
def test_generic_run_api_cannot_bypass_fixed_evaluation_plans(client, monkeypatch, fields):
    manager = client.app.state.manager
    monkeypatch.setattr(manager, "submit", lambda *a, **k: pytest.fail("Model bypass reached queue"))
    response = client.post("/api/runs", json={"benchmark_id": "libero", "backend_id": "mujoco",
                                             "task_id": "fixture", **fields})
    assert response.status_code == 422
    assert "固定方案" in response.json()["detail"]
    assert manager.queue.empty()


def test_generic_environment_check_remains_available(client, monkeypatch):
    calls = []
    monkeypatch.setattr(client.app.state.manager, "submit",
                        lambda spec, key: calls.append(spec.model_dump()) or {"id": "smoke"})
    response = client.post("/api/runs", json={"benchmark_id": "libero", "backend_id": "mujoco",
                                             "task_id": "fixture", "policy_id": "zero"})
    assert response.status_code == 202 and response.json()["id"] == "smoke"
    assert len(calls) == 1 and calls[0]["purpose"] == "environment_smoke_test"
