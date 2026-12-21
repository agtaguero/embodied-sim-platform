import hashlib
import json
from pathlib import Path
import sqlite3

from scripts.dev.audit_data_retention import audit, audit_reports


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


def test_original_report_visible_only_in_old_project_does_not_pass_cutover(tmp_path, monkeypatch):
    old, new = tmp_path / 'old', tmp_path / 'new'
    platform = new / '.local-data/platform'
    report = old / '.local-data/validation/batch/report.json'
    report.parent.mkdir(parents=True)
    report.write_bytes(b'original proof')
    expected = hashlib.sha256(report.read_bytes()).hexdigest()
    gate = new / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'recipes': {'recipe': {'status': 'passed', 'report': str(report),
                                                       'report_sha256': expected}}}))
    raw = gate.read_bytes()
    later = platform / 'generation/native-validation-records/other-job.json'
    later.parent.mkdir(parents=True)
    later.write_text(json.dumps({'recipe_id': 'recipe', 'job_id': 'other-job'}))
    moved = new / report.relative_to(old)
    moved.parent.mkdir(parents=True)
    original_open = Path.open

    def read_current(path, *args, **kwargs):
        assert not path.resolve().is_relative_to(old), 'the old project must not supply a report'
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', read_current)
    for previous in (None, tmp_path / 'unrelated'):
        assert audit(new, platform, previous_project=previous)['gate_report_check_counts'] == {'unmapped': 1}
    result = audit(new, platform, previous_project=old)
    assert result['gate_report_checks'] == [{'recipe': 'recipe', 'path': str(report),
                                              'expected_sha256': expected, 'status': 'missing'}]
    assert result['units'][0]['status'] == 'protected_current_reference'
    moved.write_bytes(b'other proof')
    assert audit(new, platform, previous_project=old)['gate_report_check_counts'] == {'changed': 1}
    moved.write_bytes(b'original proof')
    assert audit(new, platform, previous_project=old)['gate_report_check_counts'] == {'matched': 1}
    assert gate.read_bytes() == raw


def test_report_cannot_point_back_to_old_root_via_parent_or_link(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    original = old / '.local-data/validation/batch/report.json'
    original.parent.mkdir(parents=True)
    original.write_bytes(b'original proof')
    expected = hashlib.sha256(original.read_bytes()).hexdigest()
    mapped = new / original.relative_to(old)
    mapped.parent.parent.mkdir(parents=True)
    mapped.parent.symlink_to(original.parent, target_is_directory=True)
    gate = new / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    paths = {'linked': str(original), 'parent': str(Path('../old') / original.relative_to(old))}
    gate.write_text(json.dumps({'recipes': {recipe: {'report': path, 'report_sha256': expected,
                                                    'raw_report': path, 'raw_report_sha256': expected}
                                            for recipe, path in paths.items()}}))
    result = audit(new, new / '.local-data/platform', previous_project=old)
    assert result['gate_report_check_counts'] == {'unmapped': 2}
    assert result['gate_raw_report_check_counts'] == {'unmapped': 2}


def test_raw_and_primary_reports_do_not_substitute_for_each_other(tmp_path):
    raw = '.local-data/validation/batch/raw.json'
    main = '.local-data/validation/batch/report.json'
    payload = b'x' * 2**20 + b'raw'
    raw_pin = hashlib.sha256(payload).hexdigest()
    (tmp_path / raw).parent.mkdir(parents=True)
    (tmp_path / raw).write_bytes(payload)
    gate = tmp_path / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'recipes': {'both': {
        'report': main, 'report_sha256': hashlib.sha256(b'main').hexdigest(),
        'raw_report': raw, 'raw_report_sha256': raw_pin,
    }}}))
    before = gate.read_bytes()
    result = audit_reports(tmp_path)
    assert result['gate_report_check_counts'] == {'missing': 1}
    assert result['recipes_without_any_pinned_report'] == 0
    assert result['gate_raw_report_checks'] == [{'recipe': 'both', 'path': raw,
                                                 'expected_sha256': raw_pin, 'status': 'matched'}]
    (tmp_path / raw).write_bytes(payload[:-3] + b'bad')
    (tmp_path / main).write_bytes(b'main')
    result = audit_reports(tmp_path)
    assert result['gate_report_check_counts'] == {'matched': 1}
    assert result['gate_raw_report_check_counts'] == {'changed': 1}
    (tmp_path / raw).unlink()
    assert audit_reports(tmp_path)['gate_raw_report_check_counts'] == {'missing': 1}
    assert gate.read_bytes() == before


def test_gate_only_never_opens_business_data_or_measures_archives(tmp_path, monkeypatch, capsys):
    from scripts.dev import audit_data_retention as tool

    old = tmp_path / "old"
    root = tmp_path / "new"
    output = tmp_path / "audit.json"
    source = old / ".local-data/validation/kept/report.json"
    report = root / source.relative_to(old)
    report.parent.mkdir(parents=True)
    report.write_bytes(b"proof")
    recipes = {"kept": {"report": str(source), "report_sha256": hashlib.sha256(b"proof").hexdigest()},
               "no-hash": {"report": "docs/validation/summary.json", "raw_report": str(source),
                           "raw_report_sha256": hashlib.sha256(b"different").hexdigest()},
               "pending": {"status": "pending", "raw_report": str(source)}}
    gate = root / "config/generation/capability-gate.json"
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({"recipes": recipes}))
    full = audit(root, root / ".local-data/platform", previous_project=old)

    def refuse(*args, **kwargs):
        raise AssertionError("The report check must not inspect unrelated data")

    opened = []
    original_open = Path.open

    def track_reports(path, *args, **kwargs):
        if path not in (gate, output):
            opened.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track_reports)
    monkeypatch.setattr(tool, "measure", refuse)
    monkeypatch.setattr(sqlite3, "connect", refuse)
    monkeypatch.setattr(Path, "rglob", refuse)
    monkeypatch.setattr("sys.argv", ["audit", "--gate-only", "--project", str(root),
                                     "--previous-project", str(old), "--output", str(output)])
    tool.main()
    assert opened == [report]
    result = json.loads(output.read_bytes())
    assert result["schema_version"] == "data-retention-gate.v1" and result["read_only"]
    assert not {"units", "canonical_platform"} & result.keys()
    assert result["recipes_without_pinned_report"] == 2
    assert result["recipes_without_any_pinned_report"] == 1
    for key in ("gate_sha256", "gate_report_checks", "gate_report_check_counts",
                "gate_raw_report_checks", "gate_raw_report_check_counts"):
        assert result[key] == full[key]
    assert result["gate_report_check_counts"] == {"matched": 1}
    assert result["gate_raw_report_check_counts"] == {"changed": 1}
    stdout = capsys.readouterr().out
    assert str(tmp_path) not in stdout
    assert json.loads(stdout) == {"gate_report_checks": {"matched": 1}, "gate_raw_report_checks": {"changed": 1},
                                  "recipes_without_pinned_report": 2, "recipes_without_any_pinned_report": 1}
