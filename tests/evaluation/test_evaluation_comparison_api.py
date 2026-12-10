"""HTTP boundary tests; fabricated reports are not native evaluation evidence."""
from fastapi import FastAPI, HTTPException
from io import BytesIO
import asyncio
from starlette.requests import ClientDisconnect
import pytest

from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def api():
    class Reports:
        calls = []
        downloads = []

        @property
        def core(self):
            return self

        def execution_choice(self, execution_id):
            self.calls.append(execution_id)
            if execution_id in {"missing", "corrupt"}:
                raise HTTPException(404 if execution_id == "missing" else 409, execution_id)
            return {"id": execution_id, "source_kind": "protocol_cases"}

        def create(self, ids):
            self.calls.append(ids)
            if ids[0] in {"missing", "corrupt"}:
                raise HTTPException(404 if ids[0] == "missing" else 409, ids[0])
            return {"schema_version": "protocol-execution-comparison.v1", "execution_ids": ids,
                    "sha256": "fixture", "official_benchmark_score": False}

        def get(self, report_id):
            raise HTTPException(410, "报告快照已过期，请重新生成")

        def cases(self, report_id, execution_id, *, offset, limit):
            self.calls.append((report_id, execution_id, offset, limit))
            return {"items": [{"case_id": "saved-case"}], "total": 6500, "offset": offset, "limit": limit}

        def open_export(self, report_id):
            body = b'{"value":1.0,"sha256":"immutable-fixture"}'
            stream = BytesIO(body)
            self.downloads.append(stream)
            return stream, {"Content-Length": str(len(body)), "X-Report-SHA256": "immutable-fixture",
                            "Content-Disposition": 'attachment; filename="comparison.json"'}

    service = Reports()
    app = FastAPI()
    app.state.comparison_router = mount_evaluation_comparison_api(app, service)
    with authenticated_client(app) as client:
        yield client, service


def test_report_request_preserves_selection_order_and_is_not_cached(api):
    client, service = api
    response = client.post("/api/protocol-comparisons", json={"execution_ids": ["pe-second", "pe-first"]})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["execution_ids"] == ["pe-second", "pe-first"]
    assert service.calls == [["pe-second", "pe-first"]]


def test_exact_historical_source_is_not_cached(api):
    client, service = api
    response = client.get("/api/protocol-comparison-sources/executions/pe-old-record")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"id": "pe-old-record", "source_kind": "protocol_cases"}
    assert service.calls == ["pe-old-record"]


@pytest.mark.parametrize("identifier", ["a" * 129, "1record", "bad%20record", "record%27"])
def test_invalid_exact_source_id_never_reaches_service(api, identifier):
    client, service = api
    assert client.get("/api/protocol-comparison-sources/executions/" + identifier).status_code == 422
    assert not service.calls


@pytest.mark.parametrize("record,status", [("missing", 404), ("corrupt", 409)])
def test_exact_source_preserves_history_errors(api, record, status):
    client, service = api
    assert client.get("/api/protocol-comparison-sources/executions/" + record).status_code == status
    assert service.calls == [record]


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
    from local_platform.app.factory import create_app
    from local_platform.runs.manager import Manager

    def no_probe(*args, **kwargs):
        pytest.fail("A saved-history comparison must not inspect the current runtime")

    monkeypatch.setattr(Manager, "inspect", no_probe)
    app = create_app(tmp_path)
    with authenticated_client(app) as client:
        store = app.state.manager.store
        before = store.db.total_changes
        response = client.post("/api/protocol-comparisons", json={"execution_ids": ["missing-a", "missing-b"]})
        assert response.status_code == 404
        assert client.get("/api/protocol-comparison-sources/executions/missing-a").status_code == 404
        assert store.db.total_changes == before


REPORT_ID = "pcr-" + "a" * 64


def test_saved_snapshot_page_uses_bounded_offset_without_regeneration(api):
    client, service = api
    response = client.get(f"/api/protocol-comparisons/{REPORT_ID}/executions/pe-first/cases?offset=6480&limit=20")
    assert response.status_code == 200
    assert response.json() == {"items": [{"case_id": "saved-case"}], "total": 6500, "offset": 6480, "limit": 20}
    assert response.headers["cache-control"] == "no-store"
    assert service.calls == [(REPORT_ID, "pe-first", 6480, 20)]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", f"offset={2**63}"])
def test_snapshot_pages_reject_unbounded_requests(api, query):
    client, service = api
    assert client.get(f"/api/protocol-comparisons/{REPORT_ID}/executions/pe-first/cases?{query}").status_code == 422
    assert not service.calls


def test_missing_snapshot_is_explicitly_expired(api):
    client, _ = api
    response = client.get(f"/api/protocol-comparisons/{REPORT_ID}")
    assert response.status_code == 410
    assert "重新生成" in response.json()["detail"]


def test_export_stream_preserves_stored_numeric_bytes_and_closes_descriptor(api):
    client, service = api
    response = client.get(f"/api/protocol-comparisons/{REPORT_ID}/export")
    assert response.status_code == 200
    assert response.content == b'{"value":1.0,"sha256":"immutable-fixture"}'
    assert response.headers["x-report-sha256"] == "immutable-fixture"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert len(service.downloads) == 1 and service.downloads[0].closed
    assert not service.calls


@pytest.mark.parametrize("identifier", ["pcr-invalid", "pcr-" + "A" * 64, "pcr-" + "a" * 65])
def test_snapshot_identifiers_are_strict(api, identifier):
    client, service = api
    assert client.get(f"/api/protocol-comparisons/{identifier}/export").status_code == 422
    assert not service.downloads


@pytest.mark.parametrize("event", ["http.response.start", "http.response.body"])
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
def test_export_closes_descriptor_when_asgi_disconnects_or_cancels(api, event, failure):
    client, service = api
    endpoint = next(route.endpoint for route in client.app.state.comparison_router.routes
                    if getattr(route, "path", "").endswith("/{report_id}/export"))
    response = endpoint(REPORT_ID)

    async def send(message):
        if message["type"] == event:
            raise failure()

    async def receive():
        raise AssertionError("ASGI 2.4 must observe send failures directly")

    with pytest.raises(ClientDisconnect if failure is OSError else asyncio.CancelledError):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert service.downloads[0].closed
