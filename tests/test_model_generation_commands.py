"""Durable collection command fixtures; no model or native execution evidence."""
import json
import sqlite3
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.model_control import digest
from local_platform.model_generation.api import mount_model_generation_api
from local_platform.model_generation.service import ModelGenerationService
from local_platform.resource_evaluation.service import ResourceEvaluationService
from local_platform.server import Store


@pytest.fixture
def commands(tmp_path, monkeypatch):
    store = Store(tmp_path / 'commands')
    manager = SimpleNamespace(store=store, directory=store.directory, executing=set())
    evaluation = SimpleNamespace(bindings=SimpleNamespace(composed=None, repo=None, leases=None),
                                 _key=ResourceEvaluationService._key)
    service = ModelGenerationService(manager, evaluation, SimpleNamespace(), None)
    verified = []
    monkeypatch.setattr(service, '_verify', lambda plan,state: verified.append(plan['id']))

    def unexpected(*args, **kwargs):
        pytest.fail('Command tests must not build or schedule native/model execution')

    monkeypatch.setattr(service, '_schedule', unexpected)
    monkeypatch.setattr(service, '_build', unexpected)
    manager.terminate = manager.cancel = unexpected
    app = FastAPI()
    mount_model_generation_api(app, service)
    with TestClient(app) as client:
        yield service, store, client, verified
    service.close()
    assert service.thread is None
    store.db.close()


def saved_plan(commands, identifier='plan', *, status='READY', elapsed=0):
    _, store, _, _ = commands
    request = {'name':'Command fixture', 'target_episodes':1, 'max_candidates':1, 'max_total_seconds':10,
               'max_attempt_bytes':1024**2, 'max_storage_bytes':2*1024**2, 'minimum_free_bytes':0}
    plan = {'id':identifier, 'created_at':'2026-11-02T00:00:00Z', 'request':request,
            'model_id':'synthetic-model', 'resource_binding':{'instances':[{'source_family_id':'synthetic-family'}]}}
    plan['plan_sha256'] = digest(plan)
    state = {'status':status, 'archived':False, 'elapsed_before_seconds':elapsed, 'active_since':None,
             'reserved_storage_bytes':0, 'reason':'retained diagnostic' if status != 'READY' else None}
    with store.lock, store.db:
        store.db.execute('INSERT INTO model_generation_plans VALUES(?,?,?,?,?,?)',
                         (identifier,plan['created_at'],json.dumps(plan),json.dumps(state),None,digest(request)))
    return identifier


def command(service, operation, identifier, key=None):
    return (service.execute_plan if operation == 'execute' else service.resume)(identifier,key)


@pytest.mark.parametrize('operation', ['execute', 'resume'])
def test_lost_response_replays_current_plan_without_second_activation(commands, monkeypatch, operation):
    service, store, _, verified = commands
    identifier = saved_plan(commands, status='READY' if operation == 'execute' else 'CANCELLED')
    original = service.get_plan

    def lost_response(*args):
        raise ConnectionError('response lost after command commit')

    monkeypatch.setattr(service, 'get_plan', lost_response)
    with pytest.raises(ConnectionError):
        command(service,operation,identifier,'lost-response')
    receipt = service.get_control_receipt('lost-response')
    assert receipt['plan_id'] == identifier and receipt['operation'] == operation
    assert receipt['idempotency_key'] == 'lost-response' and receipt['created_at']
    assert service._load(identifier)[1]['status'] == 'RUNNING'
    before = list(store.db.iterdump())
    monkeypatch.setattr(service, 'get_plan', original)
    assert command(service,operation,identifier,'lost-response')['status'] == 'RUNNING'
    assert list(store.db.iterdump()) == before and verified == [identifier]


@pytest.mark.parametrize('operation', ['execute', 'resume'])
def test_consumed_command_does_not_reactivate_after_budget_exhaustion_without_attempt(commands, operation):
    service, store, _, verified = commands
    identifier = saved_plan(commands, status='READY' if operation == 'execute' else 'CANCELLED', elapsed=10)
    assert command(service,operation,identifier,'once')['status'] == 'RUNNING'
    service._tick(identifier)
    before = list(store.db.iterdump())
    result = command(service,operation,identifier,'once')
    assert result['status'] == 'BUDGET_EXHAUSTED' and result['attempts'] == []
    assert result['reason'] == '总时间预算耗尽'
    assert list(store.db.iterdump()) == before and verified == [identifier]


@pytest.mark.parametrize('status', ['COMPLETE', 'CANCELLED', 'BLOCKED'])
def test_replay_precedes_terminal_and_archived_validation(commands, monkeypatch, status):
    service, store, _, verified = commands
    identifier = saved_plan(commands, status='CANCELLED')
    service.resume(identifier,'accepted')
    _, state = service._load(identifier)
    state.update(status=status, archived=True, active_since=None)
    service._state(identifier,state)
    before = list(store.db.iterdump())

    def fail_verify(*args):
        pytest.fail('An accepted command must not be verified or executed again')

    monkeypatch.setattr(service, '_verify', fail_verify)
    current = service.resume(identifier,'accepted')
    assert current['status'] == status and current['archived']
    assert list(store.db.iterdump()) == before and verified == [identifier]


def test_key_binds_both_plan_and_operation_and_new_resume_requires_idle_plan(commands):
    service, store, _, _ = commands
    left, right = saved_plan(commands,'left'), saved_plan(commands,'right')
    service.execute_plan(left,'shared-command')
    before = list(store.db.iterdump())
    for identifier, operation in ((right,'execute'), (left,'resume'), (right,'resume')):
        with pytest.raises(HTTPException,match='同一幂等键') as error:
            command(service,operation,identifier,'shared-command')
        assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        service.resume(left,'new-resume')
    assert error.value.status_code == 409
    assert service.get_control_receipt('new-resume') is None
    assert list(store.db.iterdump()) == before
    assert service.execute_plan(right,'independent-command')['status'] == 'RUNNING'
    _, state = service._load(left)
    service._halt(left,state,'CANCELLED')
    assert service.resume(left,'new-resume')['status'] == 'RUNNING'
    assert service.get_control_receipt('new-resume')['operation'] == 'resume'


@pytest.mark.parametrize('status', ['RUNNING', 'CANCELLING', 'COMPLETE'])
def test_execute_noop_still_records_accepted_key(commands, status):
    service, _, _, verified = commands
    identifier = saved_plan(commands,status=status)
    before = service._load(identifier)[1]
    assert service.execute_plan(identifier,'accepted-noop')['status'] == status
    assert service._load(identifier)[1] == before and verified == []
    assert service.get_control_receipt('accepted-noop')['operation'] == 'execute'


def test_no_key_retains_legacy_execute_and_resume_behavior(commands):
    service, store, client, verified = commands
    identifier = saved_plan(commands)
    base = '/api/model-generation/plans/' + identifier
    assert client.post(base+'/execute').status_code == 202
    before = service._load(identifier)[1]
    assert client.post(base+'/execute').status_code == 202
    assert service._load(identifier)[1] == before
    assert client.post(base+'/resume').status_code == 409
    for _ in range(2):
        _, state = service._load(identifier)
        service._halt(identifier,state,'BUDGET_EXHAUSTED')
        assert client.post(base+'/resume').json()['status'] == 'RUNNING'
    assert verified == [identifier]*3
    assert store.db.execute('SELECT COUNT(*) FROM model_generation_control_commands').fetchone()[0] == 0


@pytest.mark.parametrize('operation', ['execute', 'resume'])
def test_http_idempotency_header_replays_after_terminal_state(commands, operation):
    service, _, client, verified = commands
    identifier = saved_plan(commands,status='READY' if operation == 'execute' else 'CANCELLED',elapsed=10)
    url = '/api/model-generation/plans/'+identifier+'/'+operation
    headers = {'Idempotency-Key':'http-command'}
    first = client.post(url,headers=headers)
    assert first.status_code == 202 and first.json()['status'] == 'RUNNING'
    service._tick(identifier)
    replay = client.post(url,headers=headers)
    assert replay.status_code == 202 and replay.json()['status'] == 'BUDGET_EXHAUSTED'
    assert verified == [identifier]
    for key in ('', 'x'*129):
        assert client.post(url,headers={'Idempotency-Key':key}).status_code == 422
    assert service.get_control_receipt('http-command')['operation'] == operation


@pytest.mark.parametrize('operation', ['execute', 'resume'])
def test_validation_failure_does_not_consume_key(commands, monkeypatch, operation):
    service, store, _, _ = commands
    identifier = saved_plan(commands,status='READY' if operation == 'execute' else 'CANCELLED')
    before = list(store.db.iterdump())
    original = service._verify

    def blocked(*args):
        raise HTTPException(409,'test identity drift')

    monkeypatch.setattr(service, '_verify', blocked)
    with pytest.raises(HTTPException,match='identity drift'):
        command(service,operation,identifier,'retry-validation')
    assert service.get_control_receipt('retry-validation') is None
    assert list(store.db.iterdump()) == before
    monkeypatch.setattr(service, '_verify', original)
    assert command(service,operation,identifier,'retry-validation')['status'] == 'RUNNING'


@pytest.mark.parametrize('operation', ['execute', 'resume'])
def test_receipt_insert_failure_rolls_back_activation(commands, operation):
    service, store, _, _ = commands
    identifier = saved_plan(commands,status='READY' if operation == 'execute' else 'CANCELLED')
    store.db.execute("CREATE TEMP TRIGGER reject_command BEFORE INSERT ON model_generation_control_commands "
                     "BEGIN SELECT RAISE(ABORT,'controlled receipt write failure'); END")
    before = service._load(identifier)[1]
    with pytest.raises(sqlite3.IntegrityError,match='receipt write failure'):
        command(service,operation,identifier,'atomic-command')
    assert service._load(identifier)[1] == before
    assert service.get_control_receipt('atomic-command') is None
    assert not store.db.in_transaction
    store.db.execute('DROP TRIGGER reject_command')
    assert command(service,operation,identifier,'atomic-command')['status'] == 'RUNNING'


def test_receipt_survives_new_service_and_connection(commands, monkeypatch):
    service, store, _, _ = commands
    identifier = saved_plan(commands,status='CANCELLED',elapsed=10)
    service.resume(identifier,'durable-command')
    service._tick(identifier)
    receipt = service.get_control_receipt('durable-command')
    service.close()
    reopened_store = Store(store.directory)
    manager = SimpleNamespace(store=reopened_store,directory=store.directory,executing=set())
    reopened = ModelGenerationService(manager,service.evaluation,SimpleNamespace(),None)

    def unexpected(*args):
        pytest.fail('A persisted receipt must be replayed before revalidation')

    monkeypatch.setattr(reopened, '_verify', unexpected)
    try:
        before = list(reopened_store.db.iterdump())
        assert reopened.get_control_receipt('durable-command') == receipt
        result = reopened.resume(identifier,'durable-command')
        assert result['status'] == 'BUDGET_EXHAUSTED' and result['attempts'] == []
        assert list(reopened_store.db.iterdump()) == before
    finally:
        reopened.close()
        reopened_store.db.close()


def test_receipt_lookup_is_readonly_and_control_keys_are_separate_from_plan_keys(commands):
    service, store, _, _ = commands
    identifier = saved_plan(commands)
    with store.db:
        store.db.execute('UPDATE model_generation_plans SET idempotency_key=? WHERE id=?',('reused-text',identifier))
    assert service.execute_plan(identifier,'reused-text')['status'] == 'RUNNING'
    before = list(store.db.iterdump())
    assert service.get_control_receipt('reused-text')['plan_id'] == identifier
    assert service.get_control_receipt('unknown') is None
    assert service.get_control_receipt(None) is None
    assert list(store.db.iterdump()) == before
