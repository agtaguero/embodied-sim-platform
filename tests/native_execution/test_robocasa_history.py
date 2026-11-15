"""Retired execution cannot be recreated through public routes."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from local_platform.robocasa_execution.api import mount_robocasa_execution_api
from local_platform.robocasa_execution.service import RoboCasaExecutionService
from tests.native_execution.robocasa_history_fixture import created

def test_api_retains_history_and_qualification_but_retires_execution(robocasa_history_fixture_service):
    execution, stream = created(robocasa_history_fixture_service)  # Synthetic historical record.
    app = FastAPI()
    mount_robocasa_execution_api(app, robocasa_history_fixture_service)
    with TestClient(app) as client:
        prefix = "/api/robocasa-executions"
        options = client.get(prefix + "/options").json()
        assert options["retired"] and all(not row["executable"] for row in options["plans"]["items"])
        path = f"{prefix}/{execution['id']}/streams/{stream}"
        value = client.get(prefix + "/" + execution["id"]).json()
        assert value["retired"] and not value["can_execute"] and not value["can_resume"]
        assert all(not row["can_execute"] and not row["can_resume"] for row in value["streams"])
        assert value["requested_cases"] == 8 and value["official_denominator"] == 200
        assert client.get(prefix).json()["total"] == 1
        assert client.get(path + "/attempts?limit=1").json()["total"] == 0
        for endpoint in (prefix, prefix + "/preview", path + "/execute", path + "/resume"):
            assert client.post(endpoint, json=robocasa_history_fixture_service.test.payload).status_code in (404, 405)
        assert client.get(prefix + "?limit=101").status_code == 422
        assert client.get(path + "/attempts?offset=-1").status_code == 422
        assert client.post(prefix + "/models/validate", json={"name": "Explicit qualification"}).status_code == 202
        assert client.get(prefix + "/models/synthetic-model").json()["algorithm"] == "pi05-libero"
        assert client.post(prefix + "/models/synthetic-model/cancel").status_code == 200



def test_retired_service_has_no_execution_core():
    assert all(not hasattr(RoboCasaExecutionService, name) for name in
               ('create', 'preview', 'enqueue', 'prepare_run', 'execute_environment'))
