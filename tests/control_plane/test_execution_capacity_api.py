"""The capacity endpoint changes only a bounded, idle local budget."""
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.execution_capacity.api import mount_execution_capacity_api


def test_api_unavailable_busy_configuration_and_strict_validation(tmp_path):
    capacity = ExecutionCapacity(tmp_path)
    app = FastAPI()
    mount_execution_capacity_api(app, capacity)
    try:
        with TestClient(app) as client:
            initial = client.get("/api/execution-capacity")
            assert initial.status_code == 200 and initial.json()["status"] == "unavailable"
            assert initial.json()['execution_backend'] == 'local'
            capacity.cluster_execution = object()
            remote = client.get('/api/execution-capacity').json()
            assert remote['execution_backend'] == 'kubernetes' and remote['budget_scope'] == 'controller_local'
            capacity.cluster_execution = None
            assert client.put("/api/execution-capacity/config", json={"cpu_slots": 2}).status_code == 503
            capacity.start()
            configured = client.put("/api/execution-capacity/config", json={"cpu_slots": 2})
            assert configured.status_code == 200
            assert configured.json()["cpu_slots"] == 2
            assert configured.json()["configuration_version"] == 2
            assert str(tmp_path) not in json.dumps(configured.json())
            for invalid in ({"cpu_slots": 0}, {"cpu_slots": True}, {"cpu_slots": "2"},
                            {"cpu_slots": 2.0}, {"cpu_slots": 1, "gpu_slots": 2}, {}):
                assert client.put("/api/execution-capacity/config", json=invalid).status_code == 422
            lease = capacity.claim("generation", "active", "cpu_shared")
            active = client.get("/api/execution-capacity").json()
            assert active["active"][0]["run_id"] == "active"
            assert client.put("/api/execution-capacity/config", json={"cpu_slots": 1}).status_code == 409
            lease.release()
            assert client.put("/api/execution-capacity/config", json={"cpu_slots": 1}).status_code == 200
            capacity.begin_shutdown()
            assert client.get("/api/execution-capacity").json()["status"] == "draining"
            assert client.put("/api/execution-capacity/config", json={"cpu_slots": 2}).status_code == 409
    finally:
        capacity.close()


def test_resource_pause_keeps_http_and_queue_visible(tmp_path, monkeypatch):
    import time
    gate = tmp_path / 'guard.json'
    monkeypatch.setenv('SIM_PLATFORM_EXECUTION_GATE', str(gate))
    capacity = ExecutionCapacity(tmp_path).start()
    app = FastAPI()
    mount_execution_capacity_api(app, capacity)
    try:
        with TestClient(app) as client:
            paused = client.get('/api/execution-capacity')
            assert paused.status_code == 200
            assert paused.json()['status'] == 'paused'
            assert paused.json()['execution_gate']['allowed'] is False
            gate.write_text(json.dumps({'monotonic': time.monotonic(), 'allowed': True}))
            assert client.get('/api/execution-capacity').json()['status'] == 'ready'
    finally:
        capacity.close()
