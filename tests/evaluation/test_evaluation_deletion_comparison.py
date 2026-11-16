"""Deletion filters current choices, while published comparison evidence survives."""
import pytest
from fastapi import HTTPException

from local_platform.evaluation.comparison.reports import ComparisonReportStore


def tombstone(store, kind, identifier):
    with store.lock, store.db:
        store.db.execute("CREATE TABLE IF NOT EXISTS evaluation_deletions "
                         "(kind TEXT,id TEXT,deleted_at TEXT,PRIMARY KEY(kind,id))")
        store.db.execute("INSERT INTO evaluation_deletions VALUES(?,?,?)", (kind, identifier, "2026-11-04T00:00:00Z"))


def test_published_report_survives_deletion_but_new_comparison_is_rejected(evaluation_comparison_saved, tmp_path):
    first, second = evaluation_comparison_saved.create('pe-first'), evaluation_comparison_saved.create('pe-second')
    reports = ComparisonReportStore(evaluation_comparison_saved.service, tmp_path / 'reports')
    report = reports.create([first['id'], second['id']])
    original = reports.get(report['id'])
    tombstone(evaluation_comparison_saved.store, 'protocol_execution', first['id'])
    assert reports.get(report['id']) == original
    with pytest.raises(HTTPException) as error:
        reports.create([first['id'], second['id']])
    assert error.value.status_code == 409
