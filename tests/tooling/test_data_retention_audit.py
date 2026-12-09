import hashlib
import json
import sqlite3

from scripts.dev.audit_data_retention import audit


def test_protects_references_without_turning_unreferenced_data_into_garbage(tmp_path):
    local = tmp_path / '.local-data'
    for folder in ['validation/current', 'validation/history', 'validation/unknown',
                   'validation/db-reference', 'retired-worktree-assets/day/old', 'platform']:
        (local / folder).mkdir(parents=True)
    report = local / 'validation/current/report.json'
    report.write_text('{"passed":true}')
    gate = tmp_path / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'recipes': {'recipe': {'status': 'passed', 'report': str(report),
                          'report_sha256': hashlib.sha256(report.read_bytes()).hexdigest()}}}))
    docs = tmp_path / 'docs/validation'
    docs.mkdir(parents=True)
    (docs / 'old.json').write_text(json.dumps({'evidence': '.local-data/validation/history/proof.json',
        'unrelated_project': '/another/project/.local-data/validation/unknown/proof.json'}))
    with sqlite3.connect(local / 'platform/platform.sqlite3') as db:
        db.execute('CREATE TABLE data(value TEXT)')
        db.execute('INSERT INTO data VALUES (?)', (json.dumps({'input': str(local / 'validation/db-reference/data')}),))
    result = audit(tmp_path, local / 'platform')
    rows = {x['path']: x for x in result['units']}
    assert rows['.local-data/validation/current']['status'] == 'protected_current_reference'
    assert rows['.local-data/validation/db-reference']['status'] == 'protected_current_reference'
    assert rows['.local-data/validation/history']['status'] == 'retained_historical_evidence'
    assert rows['.local-data/validation/unknown']['status'] == 'retained_pending_dependency_review'
    assert rows['.local-data/retired-worktree-assets/day/old']['status'] == 'retained_archive_unique_or_recovery'
    assert all(not x['delete_authorized'] for x in rows.values())
    assert result['gate_report_check_counts'] == {'matched': 1}
    report.write_text('changed')
    assert audit(tmp_path, local / 'platform')['gate_report_check_counts'] == {'changed': 1}


def test_project_relative_gate_reports_resolve_against_the_project(tmp_path):
    local = tmp_path / '.local-data'
    (local / 'validation/current').mkdir(parents=True)
    (local / 'platform').mkdir()
    report = local / 'validation/current/report.json'
    report.write_text('{"passed":true}')
    gate = tmp_path / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'recipes': {'recipe': {'status': 'passed', 'report': '.local-data/validation/current/report.json',
                          'report_sha256': hashlib.sha256(report.read_bytes()).hexdigest()}}}))
    result = audit(tmp_path, local / 'platform')
    assert result['gate_report_check_counts'] == {'matched': 1}
    assert {x['path']: x for x in result['units']}['.local-data/validation/current']['status'] == 'protected_current_reference'

def test_explicit_previous_root_reads_relocated_evidence_without_changing_the_gate(tmp_path):
    first, moved = tmp_path / 'old', tmp_path / 'new'
    report = first / '.local-data/validation/batch/report.json'
    report.parent.mkdir(parents=True)
    report.write_bytes(b'original proof')
    gate = first / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'recipes': {'fixed': {'status': 'passed', 'report': str(report),
        'report_sha256': hashlib.sha256(report.read_bytes()).hexdigest()}}}))
    raw = gate.read_bytes()
    first.rename(moved)
    result = audit(moved, moved / '.local-data/platform', previous_project=first)
    assert result['gate_report_check_counts'] == {'matched': 1}
    assert result['units'][0]['status'] == 'protected_current_reference'
    assert (moved / gate.relative_to(first)).read_bytes() == raw
