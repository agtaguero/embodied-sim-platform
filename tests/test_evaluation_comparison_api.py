"""HTTP boundary tests; fabricated reports are not native evaluation evidence."""
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_comparison_api import mount_evaluation_comparison_api


@pytest.fixture
def api():
    class Reports:
        calls = []

        def compare(self, ids):
            self.calls.append(ids)
            if ids[0] in {"missing", "corrupt"}:
                raise HTTPException(404 if ids[0] == "missing" else 409, ids[0])
            return {"schema_version": "protocol-execution-comparison.v1", "execution_ids": ids,
                    "sha256": "fixture", "official_benchmark_score": False}

    service = Reports()
    app = FastAPI()
    mount_evaluation_comparison_api(app, service)
    with TestClient(app) as client:
        yield client, service


def test_report_request_preserves_selection_order_and_is_not_cached(api):
    client, service = api
    response = client.post("/api/protocol-comparisons", json={"execution_ids": ["pe-second", "pe-first"]})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["execution_ids"] == ["pe-second", "pe-first"]
    assert service.calls == [["pe-second", "pe-first"]]


@pytest.mark.parametrize("body", [
    {}, {"execution_ids": ["one"]}, {"execution_ids": ["a", "b", "c", "d", "e"]},
    {"execution_ids": ["same", "same"]}, {"execution_ids": "a,b"},
    {"execution_ids": [True, "b"]}, {"execution_ids": ["a" * 129, "b"]},
    {"execution_ids": ["../record", "b"]}, {"execution_ids": ["a", "b"], "execute": True},
])
def test_invalid_selection_never_reaches_report_service(api, body):
    client, service = api
    assert client.post("/api/protocol-comparisons", json=body).status_code == 422
    assert not service.calls


@pytest.mark.parametrize("record, status", [("missing", 404), ("corrupt", 409)])
def test_unavailable_or_invalid_history_is_not_silently_compared(api, record, status):
    client, _ = api
    response = client.post("/api/protocol-comparisons", json={"execution_ids": [record, "valid"]})
    assert response.status_code == status


def test_request_body_is_bounded_even_without_content_length(api):
    client, service = api
    response = client.post("/api/protocol-comparisons", content=iter([b" " * (256 * 1024), b"{}"]),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert not service.calls


def test_platform_mount_reads_history_without_runtime_inspection(tmp_path, monkeypatch):
    from local_platform.server import create_app, Manager

    def no_probe(*args, **kwargs):
        pytest.fail("A saved-history comparison must not inspect the current runtime")

    monkeypatch.setattr(Manager, "inspect", no_probe)
    app = create_app(tmp_path)
    with TestClient(app) as client:
        store = app.state.manager.store
        before = store.db.total_changes
        response = client.post("/api/protocol-comparisons", json={"execution_ids": ["missing-a", "missing-b"]})
        assert response.status_code == 404
        assert store.db.total_changes == before
