from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.cluster_execution.api import mount_cluster_execution_api
from local_platform.cluster_execution.models import AttemptFenced


class Executor:
    def __init__(self):
        self.calls = []
        self.store = SimpleNamespace(get=lambda attempt: {'attempt_id': attempt})

    def start_worker(self, attempt_id, **fields):
        self.calls.append((attempt_id, fields))
        if fields['token'] != 'current-token':
            raise AttemptFenced('Stale attempt identity')
        return {'accepted': True, 'attempt_id': attempt_id}

    heartbeat = start_worker
    publish = start_worker


@pytest.fixture
def api():
    executor = Executor()
    app = FastAPI()
    mount_cluster_execution_api(app, SimpleNamespace(executor=executor))
    with TestClient(app) as client:
        yield client, executor


@pytest.mark.parametrize('operation,extra', [('start', {'evidence': {'cpu_slots': 2}}),
    ('heartbeat', {'evidence': {'phase': 'running'}}), ('result', {'result': {'status': 'succeeded'}})])
def test_worker_callbacks_require_authentication_and_forward_fence(api, operation, extra):
    client, executor = api
    url = '/api/cluster-execution/attempts/attempt-1/' + operation
    body = {'fencing_token': 42, 'pod_uid': 'pod-uid', **extra}
    assert client.post(url, json=body).status_code == 401
    assert not executor.calls
    assert client.post(url, json=body, headers={'Authorization': 'Bearer stale'}).status_code == 403
    result = client.post(url, json=body, headers={'Authorization': 'Bearer current-token'})
    assert result.status_code == 200
    assert result.json()['accepted'] is True
    assert executor.calls[-1] == ('attempt-1', {**body, 'token': 'current-token'})


def test_worker_cannot_supply_another_identity_field(api):
    client, executor = api
    result = client.post('/api/cluster-execution/attempts/attempt-1/start', json={
        'fencing_token': 1, 'pod_uid': 'pod-uid', 'evidence': {}, 'run_id': 'another-run'},
        headers={'Authorization': 'Bearer current-token'})
    assert result.status_code == 422
    assert not executor.calls


def test_unconfigured_cluster_fails_without_local_fallback():
    app = FastAPI()
    mount_cluster_execution_api(app, None)
    with TestClient(app) as client:
        assert client.get('/api/cluster-execution').status_code == 503
        result = client.post('/api/cluster-execution/tasks', json={
            'scope': 'generation', 'run_id': 'job-1', 'handler': 'cli.generation', 'payload': {}})
        assert result.status_code == 503
