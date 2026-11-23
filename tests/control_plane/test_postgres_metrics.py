"""Aggregate observability through the same HTTP endpoints used by the deployment."""

from contextlib import closing
import secrets

from fastapi.testclient import TestClient
import httpx

from tests.cluster_execution import test_postgres_tasks as tasks
from tests.control_plane import test_postgres_split as split

base_rig = tasks.base_rig
controllers = tasks.controllers
api_db = split.api_db


def test_scrape_observes_role_queue_and_public_rejections(postgres_credentials, controllers, api_db,
                                                          base_rig, tmp_path, monkeypatch):
    from local_platform.app.orchestrator import Orchestrator
    from local_platform.app.orchestrator_health import probes
    from local_platform.app.split_api import create_api
    from local_platform.migration.importer import activate

    credential = postgres_credentials[0]
    activate(credential, empty=True)
    _, config = split.split_config(base_rig, tmp_path)
    token = secrets.token_hex(32)
    monkeypatch.setenv("SIM_PLATFORM_CLUSTER_CONFIG", str(config))
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "api"))
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", token)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
    with TestClient(create_api()) as client:
        request = {"scope":"test","run_id":"metric-example","handler":"cpu.probe","payload":{}}
        headers = {"Idempotency-Key":"metric-test","Authorization":"Bearer " + token}
        assert client.post("/api/v2/tasks", json=request).status_code == 401
        created = client.post("/api/v2/tasks", headers=headers, json=request)
        assert created.status_code == 202
        body = client.get("/metrics").text
        for status in (401, 202):
            assert f'sim_platform_api_requests_total{{route_family="tasks",status="{status}"}} 1' in body
        assert created.json()["id"] not in body and token not in body
        with closing(Orchestrator(controllers[0].executor)) as primary, probes(primary, 0, host="127.0.0.1") as address:
            read = httpx.get(f"http://127.0.0.1:{address[1]}/metrics", trust_env=False)
            assert read.status_code == 200
            assert 'sim_platform_tasks{phase="QUEUED"} 1' in read.text
            assert "sim_platform_orchestrator_primary 1" in read.text and "sim_platform_controller_epoch 1" in read.text
            assert created.json()["id"] not in read.text and token not in read.text

            cold_root = tmp_path / "new-standby" / "platform"
            monkeypatch.setattr(controllers[1].executor.store, "directory", cold_root)
            with closing(Orchestrator(controllers[1].executor)) as standby, probes(standby, 0, host="127.0.0.1") as replica:
                read = httpx.get(f"http://127.0.0.1:{replica[1]}/metrics", trust_env=False)
                assert read.status_code == 200
                assert "sim_platform_orchestrator_primary 0" in read.text
                assert "sim_platform_replica_filesystem_free_bytes " in read.text
                assert not cold_root.exists()
