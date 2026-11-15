"""Legacy evidence remains readable without reopening retired execution paths."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.robotwin_execution.api import mount_robotwin_execution_api
from local_platform.robotwin_execution.service import RoboTwinExecutionService
from tests.native_execution.robotwin_history_fixture import created, finish_candidate


def test_history_routes_are_read_only_and_do_not_require_current_model(robotwin_history_fixture_service, monkeypatch):
    execution, stream = created(robotwin_history_fixture_service)
    result = finish_candidate(robotwin_history_fixture_service, execution, stream, success=True)
    monkeypatch.setattr(robotwin_history_fixture_service.registry, 'model', lambda *_: pytest.fail('History must use frozen evidence'))
    app = FastAPI()
    mount_robotwin_execution_api(app, robotwin_history_fixture_service)
    base = '/api/robotwin-executions'
    with TestClient(app) as client:
        value = client.get(base + '/' + execution['id']).json()
        assert value['retired'] and value['success'] == 1
        assert all(not row['can_execute'] and not row['can_resume'] for row in value['streams'])
        for path in ('', '/preview', f"/{execution['id']}/streams/{stream}/execute",
                     f"/{execution['id']}/streams/{stream}/resume"):
            assert client.post(base + path, json=robotwin_history_fixture_service.test.payload).status_code in (404, 405)
        token = result['token']
        path = f"{base}/{execution['id']}/streams/{stream}/candidates/{token['candidate_seed']}/{token['attempt']}"
        assert client.get(path).json()['result']['success'] is True
        Path(result['result_reference']['path']).write_text('{}')
        assert client.get(path).status_code == 409
    assert all(not hasattr(RoboTwinExecutionService, method) for method in
               ('create', 'preview', 'enqueue', 'prepare_run', 'execute_environment'))


def test_corrupt_admission_binding_is_never_presented_as_unbound(robotwin_history_fixture_service):
    execution, stream = created(robotwin_history_fixture_service)
    with robotwin_history_fixture_service.store.db:
        robotwin_history_fixture_service.store.db.execute("UPDATE robotwin_admission_streams SET binding='{}' WHERE id=?", (stream,))
    with pytest.raises(HTTPException) as error:
        robotwin_history_fixture_service.get(execution['id'])
    assert error.value.status_code == 409
