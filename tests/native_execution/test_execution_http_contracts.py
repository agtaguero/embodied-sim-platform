"""Public execution, stream and Run contracts with synthetic native workers."""
from fastapi.testclient import TestClient

from local_platform.runs.api import mount_runs_api
from tests.native_execution import test_maniskill_native_service as maniskill
from tests.native_execution import test_robotwin_serial_service as robotwin

maniskill_service = maniskill.fixture
robotwin_service = robotwin.fixture


def check_execution(manager, client, route, request, expected_metrics):
    mount_runs_api(client.app, manager)
    headers = {"Idempotency-Key": "freeze"}
    created = client.post(route, json=request, headers=headers)
    assert created.status_code == 201, created.text
    execution = created.json()
    execution_id = execution["id"]
    assert client.post(route, json=request, headers=headers).json()["id"] == execution_id
    conflict = client.post(route, json={**request, "name": "another execution"}, headers=headers)
    assert conflict.status_code == 409 and "幂等键" in conflict.json()["detail"]
    [stream] = execution["streams"]
    assert execution["requested_cases"] == len(stream["case_ids"]) == 2
    stream_id = stream["stream_id"]
    url = f"{route}/{execution_id}/streams/{stream_id}"
    assert client.post(url + "/execute", json={"wall_seconds": 0}).status_code == 422
    queued = client.post(url + "/execute", json={}, headers=headers)
    assert queued.status_code == 200, queued.text
    run_id = queued.json()["streams"][0]["run_id"]
    assert client.post(url + "/execute", json={}, headers=headers).status_code == 409
    with TestClient(client.app) as reloaded:
        assert reloaded.get(f"{route}/{execution_id}").json()["streams"][0]["run_id"] == run_id
        attempts = reloaded.get(url + "/attempts").json()
        assert attempts["total"] == 1 and attempts["items"][0]["run_id"] == run_id
        run_url = f"/api/runs/{run_id}"
        assert reloaded.get(run_url).json()["status"] == "queued"
        events = reloaded.get(run_url + "/logs").json()
        assert events["lines"]
        assert reloaded.get(run_url + "/logs", params={"cursor": events["cursor"]}).json()["lines"] == []
        manager.execute(run_id)
        attempt_url = f"{url}/attempts/{run_id}"
        detail = reloaded.get(attempt_url).json()
        assert (detail["execution_id"], detail["stream_id"], detail["run_id"]) == (execution_id, stream_id, run_id)
        assert len(detail["result"]["cases"]) == 2 and detail["result"]["metrics"] == expected_metrics
        tail = reloaded.get(attempt_url + "/logs", params={"channel": "native"}).json()
        assert tail["run_id"] == run_id and tail["channel"] == "native" and "text" in tail and "cursor" not in tail
        assert reloaded.get(attempt_url + "/logs?channel=unavailable").status_code == 422
        assert reloaded.get(url + "/attempts/unknown").status_code == 404


def test_maniskill_http_execution_survives_refresh(maniskill_service, monkeypatch):
    manager, _, _, _, plan, _, _, client = maniskill_service
    maniskill.fake_execution(maniskill_service, monkeypatch)
    check_execution(manager, client, "/api/maniskill-executions", {"plan_id": plan["id"]},
                    {"success_once": 1.0, "success_at_end": 0.0})


def test_robotwin_serial_http_execution_survives_refresh(robotwin_service, monkeypatch):
    manager, _, plan, client = robotwin_service
    robotwin.fake_native(manager, monkeypatch)
    check_execution(manager, client, "/api/robotwin-serial-executions",
                    {"plan_id": plan["id"], "model_id": "current"}, {"success": 0.5})
