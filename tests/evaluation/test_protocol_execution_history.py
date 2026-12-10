"""Synthetic historical rows: read/cancel/delete only, never native admission."""
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.protocol_execution.history_controllers import controller_summary, recover_controllers
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager


@pytest.fixture
def history(evaluation_comparison_saved):
    manager = Manager(evaluation_comparison_saved.store.directory)
    plans = ProtocolPlanService(manager.directory)
    raw = ProtocolExecutionService(manager, plans)
    lifecycle, _, wrapped = bind_evaluation_lifecycle(manager, plans, protocol_execution=raw)
    service = wrapped['protocol_execution']
    manager.register_run_handler("protocol_cases", service)
    value = evaluation_comparison_saved.create('pe-history')

    def enqueue(index=0, *, controller=None, driver=False):
        run, _ = manager.store.create({'source_kind': 'protocol_cases', 'protocol_execution_id': value['id'],
            **({'protocol_task_controller': True} if driver else {}),
            **({'protocol_task_controller_id': controller} if controller else {})}, {}, None)
        with manager.store.db:
            if driver:
                manager.store.db.execute('INSERT INTO protocol_task_attempts VALUES(?,?,?,?,?,?,0)',
                    (value['id'], value['plan']['cases'][index]['case_id'], 1, run['id'], 'queued', None))
            else:
                manager.store.db.execute('''INSERT INTO protocol_case_attempts
                    (execution_id,case_id,ordinal,run_id,status,created_at) VALUES(?,?,?,?,?,?)''',
                    (value['id'], value['plan']['cases'][index]['case_id'], 1, run['id'], 'queued', run['created_at']))
            manager.store.db.execute('UPDATE protocol_executions SET started=1 WHERE id=?', (value['id'],))
        return run['id']

    manager.compute_lock.start()
    yield SimpleNamespace(manager=manager, raw=raw, service=service, lifecycle=lifecycle, value=value, enqueue=enqueue)
    manager.compute_lock.close()
    manager.store.db.close()
    manager.models.db.close()


def test_history_reads_never_offer_writers_and_preserve_deleted_case_result(history):
    h = history
    before = h.manager.store.db.execute('SELECT document,sha256 FROM protocol_executions').fetchone()
    for service in (h.raw, h.service):
        assert all(not hasattr(service, name) for name in ('create', 'preview', 'options', 'execute', 'resume', '_verify'))
    run_id = h.enqueue()
    result = {'execution_status': 'completed', 'episodes': [{'success': True, 'steps': 2}], 'fixture_media': 'large-body'}
    h.manager.store.update(run_id, status='succeeded', result=result)
    h.manager.delete(run_id)
    detail = h.service.case(h.value['id'], h.value['plan']['cases'][0]['case_id'])
    assert detail['result'] == result and detail['run_deleted'] and not detail['run_artifacts_available']
    page = h.service.cases(h.value['id'], limit=1)
    assert 'fixture_media' not in page['items'][0]['result'] and page['total'] == 2
    status = h.service.get(h.value['id'])
    assert status['retired'] and not status['can_resume'] and not status['execution_available']
    assert status['progress']['denominator'] == 2 and status['progress']['success_rate'] is None
    assert not status['results_complete']
    assert tuple(before) == tuple(h.manager.store.db.execute('SELECT document,sha256 FROM protocol_executions').fetchone())


def test_cancel_legacy_controller_stops_children_and_retains_deletion_barrier(history):
    h = history
    driver = h.enqueue(driver=True)
    child = h.enqueue(controller=driver)
    with pytest.raises(HTTPException, match='排队'):
        h.lifecycle.delete('protocol_execution', h.value['id'])
    h.service.cancel(h.value['id'])
    assert h.manager.store.get(driver)['status'] == h.manager.store.get(child)['status'] == 'cancelled'
    assert controller_summary(h.raw, h.value['id'])['counts']['cancelled'] == 1
    h.manager.executing.add(driver)
    try:
        with pytest.raises(HTTPException, match='会话尚未结束'):
            h.manager.delete(child)
        with pytest.raises(HTTPException, match='控制器'):
            h.lifecycle.delete('protocol_execution', h.value['id'])
    finally:
        h.manager.executing.remove(driver)
    h.manager.executing.add(child)
    try:
        with pytest.raises(HTTPException, match='回合在运行或清理'):
            h.manager.delete(driver)
    finally:
        h.manager.executing.discard(child)
    h.manager.delete(child)
    h.lifecycle.delete('protocol_execution', h.value['id'])
    assert h.service.list()['total'] == 0 and h.service.get(h.value['id'])['deleted']
    assert h.service.case(h.value['id'], h.value['plan']['cases'][0]['case_id'])['run_deleted']


def test_retired_queue_fails_before_policy_launch_and_releases_lease(history, monkeypatch):
    h = history
    driver = h.enqueue(driver=True)
    child = h.enqueue(controller=driver)
    monkeypatch.setattr(h.manager, 'policy_session', lambda *_: pytest.fail('retired queue started a model'))
    with pytest.raises(RuntimeError, match='已退役'):
        h.manager.execute(driver)
    assert not h.manager.execution_leases and not h.manager.processes and not h.manager.policy_processes
    assert h.manager.store.get(driver)['status'] == h.manager.store.get(child)['status'] == 'failed'
    assert not controller_summary(h.raw, h.value['id'])['complete']


def test_restart_never_promotes_unacknowledged_controller_to_success(history):
    h = history
    driver = h.enqueue(driver=True)
    child = h.enqueue(controller=driver)
    h.manager.store.update(driver, status='succeeded')
    h.manager.store.recover()
    recover_controllers(h.raw)
    assert h.manager.store.get(child)['status'] == 'failed'
    summary = controller_summary(h.raw, h.value['id'])
    assert not summary['active'] and not summary['complete'] and summary['counts']['failed'] == 1
    assert '已退役' in summary['errors'][0]['error']
