import importlib.util
import io
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/validation/validate_generation_matrix.py'
spec = importlib.util.spec_from_file_location('generation_matrix', SCRIPT)
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)


def test_matrix_blocks_active_and_unknown_live_work_before_start(monkeypatch):
    monkeypatch.setattr(matrix.PlatformHTTP, 'open', lambda *a, **k: io.StringIO(json.dumps([
        {'id': 'existing-user-job', 'status': 'running'}])))
    with pytest.raises(RuntimeError, match='existing-user-job'):
        matrix.live_idle('http://localhost:8080')
    monkeypatch.setattr(matrix.PlatformHTTP, 'open', lambda *a, **k: io.StringIO(json.dumps([
        {'id': 'unknown-user-job', 'status': 'new-status'}])))
    with pytest.raises(RuntimeError, match='unknown-user-job'):
        matrix.live_idle('http://localhost:8080')


def test_matrix_accepts_partial_terminal_jobs_and_checks_both_endpoints(monkeypatch):
    visited = []

    def response(client, path, **kwargs):
        visited.append(client.base_url + path)
        jobs = [{'id': 'partial-job', 'status': 'partial'},
                {'id': 'finished-job', 'status': 'succeeded'},
                {'id': 'failed-job', 'status': 'failed'}]
        return io.StringIO(json.dumps({'items': jobs} if path.endswith('generations') else jobs))

    monkeypatch.setattr(matrix.PlatformHTTP, 'open', response)
    matrix.live_idle('http://localhost:8080/')
    assert visited == ['http://localhost:8080/api/generations', 'http://localhost:8080/api/runs']


def test_matrix_admission_keeps_asset_gate_and_requires_current_full_prerequisite(tmp_path):
    items = [{'id': 'ok', 'benchmark_id': 'maniskill', 'reason': matrix.EVIDENCE_PENDING, 'identity_sha256': 'new'},
             {'id': 'asset-missing', 'benchmark_id': 'maniskill', 'reason': 'Missing objects', 'identity_sha256': 'new'},
             {'id': 'stale', 'benchmark_id': 'maniskill', 'reason': '', 'identity_sha256': 'new'},
             {'id': 'partial', 'benchmark_id': 'maniskill', 'reason': '', 'identity_sha256': 'new'}]
    for name, identity, count in [('ok', 'new', 2), ('stale', 'old', 2), ('partial', 'new', 1)]:
        (tmp_path / (name + '.json')).write_text(json.dumps(
            {'status': 'passed', 'identity_sha256': identity, 'accepted_episodes': count}))
    selected, blocked = matrix.select_recipes({'items': items}, ['maniskill'], tmp_path)
    assert [i['id'] for i in selected] == ['ok']
    assert {i['recipe_id'] for i in blocked} == {'asset-missing', 'stale', 'partial'}


def test_matrix_resume_never_relabels_old_evidence_or_uses_live_data(tmp_path):
    runtime = tmp_path / 'runtime'
    with pytest.raises(ValueError, match='live'):
        matrix.prepare_directory(runtime / '.local-data', runtime, {}, False)
    output = tmp_path / 'acceptance'
    initial = matrix.prepare_directory(output, runtime, {'task': 'identity-v1'}, False)
    (output / 'matrix.json').write_text(json.dumps(initial))
    with pytest.raises(ValueError, match='identity changed'):
        matrix.prepare_directory(output, runtime, {'task': 'identity-v2'}, True)
    assert matrix.prepare_directory(output, runtime, {'task': 'identity-v1'}, True) == initial
    with pytest.raises(ValueError, match='already exists'):
        matrix.prepare_directory(output, runtime, {'task': 'identity-v1'}, False)


def test_resume_reports_existing_failures_without_reexecuting_workers(tmp_path, monkeypatch):
    from local_platform.generation import catalog
    monkeypatch.setenv('SIM_PLATFORM_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(catalog, 'get_catalog', lambda *a, **k: {'items': [
        {'id': 'native.task', 'benchmark_id': 'maniskill', 'reason': '', 'identity_sha256': 'unchanged'}]})
    monkeypatch.setattr(matrix, 'live_idle', lambda url, **kwargs: None)
    invoked = []

    def worker(command, **kwargs):
        invoked.append(command)
        report_path = Path(command[command.index('--report') + 1])
        report_path.write_text(json.dumps({'status': 'failed', 'accepted_episodes': 1,
                                          'attempted_candidates': 8, 'error': 'budget exhausted'}))
        return type('Process', (), {'returncode': 1})()

    monkeypatch.setattr(matrix.subprocess, 'run', worker)
    output = tmp_path / 'matrix'
    args = ['--output', str(output), '--runtime-root', str(tmp_path), '--benchmark', 'maniskill', '--execute']
    assert matrix.main(args) == 1
    assert matrix.main(args + ['--resume']) == 1
    assert len(invoked) == 1
    result = json.loads((output / 'matrix.json').read_text())
    assert result['status'] == 'completed_with_failures'
    assert len(result['results']) == 1
    assert result['results'][0]['accepted_episodes'] == 1
    with pytest.raises(SystemExit):
        matrix.main(args + ['--resume', '--max-candidates', '9'])
    assert len(invoked) == 1


def test_paused_resume_retains_completed_recipe_summary(tmp_path, monkeypatch):
    from local_platform.generation import catalog
    monkeypatch.setenv('SIM_PLATFORM_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(catalog, 'get_catalog', lambda *a, **k: {'items': [
        {'id': name, 'benchmark_id': 'maniskill', 'reason': '', 'identity_sha256': name}
        for name in ('finished', 'pending')]})
    monkeypatch.setattr(matrix, 'live_idle', lambda url, **kwargs: None)
    stop = tmp_path / 'STOP'
    invoked = []

    def worker(command, **kwargs):
        invoked.append(command)
        Path(command[command.index('--report') + 1]).write_text(json.dumps(
            {'status': 'passed', 'accepted_episodes': 2, 'attempted_candidates': 2}))
        stop.touch()
        return type('Process', (), {'returncode': 0})()

    monkeypatch.setattr(matrix.subprocess, 'run', worker)
    output = tmp_path / 'matrix'
    args = ['--output', str(output), '--runtime-root', str(tmp_path), '--benchmark', 'maniskill',
            '--stop-file', str(stop), '--execute']
    assert matrix.main(args) == 1
    assert matrix.main(args + ['--resume']) == 1
    result = json.loads((output / 'matrix.json').read_text())
    assert result['status'] == 'stopped_between_recipes'
    assert [row['recipe_id'] for row in result['results']] == ['finished']
    assert len(invoked) == 1
