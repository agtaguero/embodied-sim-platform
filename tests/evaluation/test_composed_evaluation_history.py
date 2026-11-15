"""Fabricated historical SQL records test read/cancel boundaries, never execution."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

from fastapi import HTTPException
import pytest

from local_platform.composed_evaluations.service import ComposedEvaluationService, SCHEMA, RUN_SCHEMA
from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService, encoded
from local_platform.runs.manager import Manager


@pytest.fixture
def history(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    plans = ProtocolPlanService(tmp_path)
    protocol = get_protocol('libero-benchmark-default.v2')
    source = plans.create({'name': 'Fixture source', 'selection': {'protocol_id': protocol['id'],
        'expected_sha256': protocol['sha256'], 'configuration_ids': [protocol['configurations'][0]['id']],
        'overrides': {'episodes': 1}}})
    children = {f'e{i}': {'id': f'e{i}', 'status': 'succeeded', 'reasons': [], 'runnable_cases': 1,
        'blocked_cases': 0, 'started': True, 'can_resume': False, 'results_complete': True,
        'progress': {'completed_cases': 1, 'denominator': 1, 'successes': i % 2}} for i in (1, 2)}
    executions = Mock(get=lambda identifier: deepcopy(children[identifier]))
    service = ComposedEvaluationService(manager, plans, executions)
    members = [{'member_id': f'm{i}', 'source': {'plan_id': source['id']},
        'selection': {'plan_id': source['id'], 'model_id': f'model{i}', 'capture': False},
        'execution_id': f'e{i}', 'error': None, 'reasons': [], 'blocked_cases': 0, 'dispatch': None}
        for i in (1, 2)]
    definition = {'id': 'old-definition', 'schema': SCHEMA, 'created_at': '2026-11-01T00:00:00Z',
        'name': 'Historical fixture', 'members': deepcopy(members), 'aggregate_score': None,
        'official_score_available': False}
    run = {'id': 'old-run', 'plan_id': definition['id'], 'schema': RUN_SCHEMA,
        'created_at': definition['created_at'], 'members': deepcopy(members), 'operation': None,
        'creation_complete': True, 'cancel_requested': False, 'started': True}
    with service.connection(write=True) as db:
        db.execute('INSERT INTO plans VALUES(?,?,?,?,?)',
                   (definition['id'], definition['created_at'], 0, encoded(definition), digest(definition)))
        db.execute('INSERT INTO sources VALUES(?,?,?,?)',
                   (definition['id'], source['id'], encoded(source), digest(source)))
        db.execute('INSERT INTO runs VALUES(?,?,?,?,?)',
                   (run['id'], definition['id'], run['created_at'], encoded(run), digest(run)))
    monkeypatch.setattr(manager.models, 'model', lambda *_: pytest.fail('History must not probe model admission'))
    yield SimpleNamespace(service=service, manager=manager, plans=plans, source=source, children=children,
                          executions=executions, definition=definition, run=run)
    manager.store.db.close()
    manager.models.db.close()


def test_history_keeps_frozen_sources_and_independent_child_results(history):
    import json
    value = history.service.get_run('old-run')
    assert value['retired'] and not value['can_resume'] and value['results_complete']
    assert [m['execution']['progress']['successes'] for m in value['members']] == [1, 0]
    assert value['member_count'] == 2
    assert history.service.list()['total'] == history.service.list_runs()['total'] == 1
    history.service.check_export('old-definition')
    exported = json.loads(''.join(history.service.export('old-definition')))
    assert exported['frozen_source_plans'] == [history.source]
    assert exported['definition']['aggregate_score'] is None
    assert history.service._load('old-run', run=True) == history.run
    assert all(not hasattr(ComposedEvaluationService, method) for method in
               ('preview', 'options', 'create', 'copy', 'create_run', 'execute', 'resume', '_finish_creation', '_dispatch'))


@pytest.mark.parametrize('table,id_column,identifier,operation', [
    ('plans', 'id', 'old-definition', lambda s: s.get('old-definition')),
    ('sources', 'plan_id', 'old-definition', lambda s: s.check_export('old-definition')),
    ('runs', 'id', 'old-run', lambda s: s.get_run('old-run')),
])
def test_history_refuses_changed_frozen_bytes(history, table, id_column, identifier, operation):
    with history.service.connection(write=True) as db:
        db.execute(f'UPDATE {table} SET document=? WHERE {id_column}=?', ('{}', identifier))
    with pytest.raises(HTTPException, match='完整性校验失败'):
        operation(history.service)


def test_unreadable_child_keeps_failure_visible_and_prevents_complete_result(history):
    history.executions.get = Mock(side_effect=HTTPException(409, 'fixture child identity changed'))
    value = history.service.get_run('old-run')
    assert not value['results_complete'] and value['blocked_members'] == 2
    assert all('fixture child identity changed' in m['error'] for m in value['members'])
    assert not value['can_resume']


def test_cancel_records_failure_then_retries_existing_children_only(history):
    history.executions.cancel.side_effect = HTTPException(409, 'fixture still cleaning up')
    with pytest.raises(HTTPException, match='成员取消中断'):
        history.service.cancel('old-run')
    stopped = history.service._load('old-run', run=True)
    assert stopped['cancel_requested'] and not stopped['operation']['complete']
    assert 'still cleaning up' in stopped['members'][0]['error']
    history.executions.cancel.side_effect = None
    history.service.cancel('old-run')
    assert history.service._load('old-run', run=True)['operation']['complete']
    assert history.executions.cancel.call_args_list[-2:] == [call('e1'), call('e2')]
    history.executions.create.assert_not_called()
    history.executions.execute.assert_not_called()


def test_archived_history_keeps_deleted_source_and_cannot_reactivate_reference(history):
    lifecycle, plans, *_ = bind_evaluation_lifecycle(history.manager, history.plans, None, None, None)
    history.service.plans = plans
    service = lifecycle.bind_composed(history.service)
    with pytest.raises(HTTPException, match='组合方案'):
        lifecycle.delete('plan', history.source['id'])
    service.archive('old-definition')
    lifecycle.delete('plan', history.source['id'])
    assert service.get('old-definition')['archived']
    assert history.service._source('old-definition', history.source['id']) == history.source
    with pytest.raises(HTTPException, match='删除'):
        service.archive('old-definition', False)
    assert not hasattr(service, 'create_run')
