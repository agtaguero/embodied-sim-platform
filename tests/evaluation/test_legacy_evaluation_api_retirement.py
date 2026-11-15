"""Removed write routes cannot launch old evaluation or composite dispatch."""
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.protocol_execution.api import mount_protocol_execution_api
from local_platform.composed_evaluations.api import mount_composed_evaluations_api


@pytest.mark.parametrize('mount,base,writes', [
    (mount_protocol_execution_api, '/api/protocol-executions',
     ['', '/preview', '/old/execute', '/old/resume']),
    (mount_composed_evaluations_api, '/api/composed-evaluations',
     ['/preview', '/plans', '/plans/old/copy', '/plans/old/runs', '/runs/old/execute', '/runs/old/resume']),
])
def test_retired_write_paths_do_not_call_service(mount, base, writes):
    service = Mock()
    app = FastAPI()
    mount(app, service)
    with TestClient(app) as client:
        for path in writes:
            assert client.post(base + path, json={}).status_code in (404, 405)
        for route in app.routes:
            if 'POST' in getattr(route, 'methods', set()):
                assert route.path.endswith(('/cancel', '/archive'))
    assert service.mock_calls == []


def test_legacy_libero_evidence_remains_readable_without_current_admission():
    service = Mock()
    record = {'id': 'old', 'status': 'failed', 'can_resume': True, 'execution_available': True,
              'progress': {'completed_cases': 1, 'denominator': 2}}
    service.get.return_value = record
    service.list.return_value = {'items': [record], 'total': 1}
    service.cases.return_value = {'items': [{'case_id': 'c', 'result': {'success': False}}], 'total': 1}
    service.case.return_value = service.cases.return_value['items'][0]
    service.cancel.return_value = record
    app = FastAPI()
    mount_protocol_execution_api(app, service)
    with TestClient(app) as client:
        base = '/api/protocol-executions'
        for value in [client.get(base + '/old').json(), client.get(base).json()['items'][0],
                      client.post(base + '/old/cancel').json()]:
            assert value['retired'] and not value['execution_available'] and not value['can_resume']
            assert value['progress'] == record['progress']
        assert client.get(base + '/old/cases').json()['items'][0]['case_id'] == 'c'
        assert client.get(base + '/old/cases/c').json()['result'] == {'success': False}
        assert client.get(base + '?limit=101').status_code == 422
    assert record['can_resume'] is True  # Read projection must not rewrite history.
    service.create.assert_not_called()
    service.execute.assert_not_called()


def test_legacy_composition_reads_disable_parent_and_member_execution():
    service = Mock()
    record = {'id': 'old', 'can_resume': True, 'members': [
        {'member_id': 'm', 'execution': {'id': 'e', 'can_resume': True, 'execution_available': True}}]}
    service.get.return_value = record
    service.get_run.return_value = record
    service.list.return_value = service.list_runs.return_value = {'items': [record], 'total': 1}
    service.archive.return_value = service.cancel.return_value = record
    service.export.return_value = iter(['{"historical":true}'])
    app = FastAPI()
    mount_composed_evaluations_api(app, service)
    with TestClient(app) as client:
        base = '/api/composed-evaluations'
        for suffix in ['/plans/old', '/runs/old']:
            value = client.get(base + suffix).json()
            assert value['retired'] and not value['can_resume']
            assert not value['members'][0]['execution']['execution_available']
            assert not value['members'][0]['execution']['can_resume']
        for suffix in ['/plans', '/runs']:
            assert client.get(base + suffix).json()['items'][0]['retired']
        assert client.get(base + '/plans/old/export').json() == {'historical': True}
        assert client.post(base + '/runs/old/cancel').json()['retired']
        assert client.post(base + '/plans/old/archive', json={'archived': True}).json()['retired']
    assert record['can_resume'] and record['members'][0]['execution']['can_resume']
    service.create_run.assert_not_called()
    service.execute.assert_not_called()
