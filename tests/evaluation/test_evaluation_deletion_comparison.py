"""Deletion filters current choices, while published comparison evidence survives."""
import pytest
from fastapi import HTTPException

from local_platform.evaluation.comparison.service import EvaluationComparisonService
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.protocol_execution.service import ProtocolExecutionService
from tests.evaluation.test_evaluation_comparison import saved
from tests.native_execution.robotwin_history_fixture import service as robotwin_service
from tests.native_execution.robocasa_history_fixture import service as robocasa_service


def tombstone(store, kind, identifier):
    with store.lock, store.db:
        store.db.execute("CREATE TABLE IF NOT EXISTS evaluation_deletions "
                         "(kind TEXT,id TEXT,deleted_at TEXT,PRIMARY KEY(kind,id))")
        store.db.execute("INSERT INTO evaluation_deletions VALUES(?,?,?)", (kind, identifier, "2026-11-04T00:00:00Z"))


@pytest.mark.parametrize('benchmark', ['robotwin', 'robocasa'])
def test_deleted_native_sources_are_filtered_before_pagination(request, benchmark):
    service = request.getfixturevalue(benchmark + '_service')
    ProtocolExecutionService(service.manager, service.plans)
    first = service.create(service.test.payload)
    second = service.create({**service.test.payload, 'capture': False})
    core = EvaluationComparisonService(service.store)
    choices = core.native_choices if benchmark == 'robotwin' else core.robocasa_choices
    before = choices(limit=1)
    removed = before['items'][0]['id']
    retained = next(x['id'] for x in [first, second] if x['id'] != removed)
    tombstone(service.store, benchmark + '_execution', removed)
    page = choices(limit=1)
    assert page['total'] == 1 and [x['id'] for x in page['items']] == [retained]
    assert choices(offset=1, limit=1)['items'] == []
    assert choices(plan_id=service.test.payload['plan_id'], limit=1)['total'] == 1
    with pytest.raises(HTTPException) as error:
        core.execution_choice(removed)
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        core.compare([removed, retained])
    assert error.value.status_code == 409


def test_published_report_survives_deletion_but_new_comparison_is_rejected(saved, tmp_path):
    first, second = saved.create('pe-first'), saved.create('pe-second')
    reports = ComparisonReportStore(saved.service, tmp_path / 'reports')
    report = reports.create([first['id'], second['id']])
    original = reports.get(report['id'])
    tombstone(saved.store, 'protocol_execution', first['id'])
    assert reports.get(report['id']) == original
    with pytest.raises(HTTPException) as error:
        reports.create([first['id'], second['id']])
    assert error.value.status_code == 409
