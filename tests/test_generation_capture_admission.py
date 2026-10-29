from copy import deepcopy

import pytest

from local_platform.generation import capture_admission as admission
from local_platform.generation.acceptance import admission_evidence_fields


def catalog_fixture(monkeypatch, *, entry, dependencies=True, legacy_available=False):
    item = {'id': 'capture-task', 'identity_sha256': 'capture-identity',
            'task_id': 'task', 'backend_id': 'mujoco', 'capture_backend': 'portable',
            'execution': {'code_sha256': 'capture-code'}, 'available': legacy_available,
            'dependencies_available': dependencies, 'reason': 'missing assets' if not dependencies else 'capture evidence missing',
            'validation_evidence': entry if legacy_available else None}
    monkeypatch.setattr(admission.capture_catalog, 'get_catalog', lambda _: {'items': [deepcopy(item)]})
    monkeypatch.setattr(admission, 'read_json', lambda _: {'schema_version': 'capture-capability-evidence.v1',
        'recipes': {'capture-task': entry}})
    return item


@pytest.mark.parametrize('count', [1, 9, 10])
def test_capture_positive_policy_keeps_native_identity_and_reports_quantity(monkeypatch, count):
    entry = dict(identity_sha256='capture-identity', accepted_episodes=count, hardware_validated=[],
        **admission_evidence_fields(count, shortfall_reason='wall_budget_before_next_candidate'))
    old = catalog_fixture(monkeypatch, entry=entry)
    current = admission.get_catalog({})['items'][0]
    assert current['identity_sha256'] == old['identity_sha256'] and current['execution'] == old['execution']
    assert current['available'] and current['validation_accepted_episodes'] == count
    assert current['validation_quantity_shortfall'] is (count < 10)
    assert current['validation_status'] == ('validated_partial' if count < 10 else 'validated')


@pytest.mark.parametrize('fault', ['identity', 'hardware', 'dependencies', 'zero', 'policy', 'reason'])
def test_capture_partial_cannot_bypass_existing_guards(monkeypatch, fault):
    entry = dict(identity_sha256='capture-identity', accepted_episodes=6, hardware_validated=[],
        **admission_evidence_fields(6, shortfall_reason='candidate_budget'))
    if fault == 'identity': entry['identity_sha256'] = 'different'
    if fault == 'hardware': entry['hardware_validated'] = ['unverified-device']
    if fault == 'zero': entry['accepted_episodes'] = 0
    if fault == 'policy': entry['acceptance_policy'] = 'unknown'
    if fault == 'reason': entry['quantity_shortfall']['reason'] = ''
    catalog_fixture(monkeypatch, entry=entry, dependencies=fault != 'dependencies')
    current = admission.get_catalog({})['items'][0]
    assert not current['available']
    if fault == 'dependencies': assert current['reason'] == 'missing assets'


def test_capture_unmarked_historical_evidence_keeps_its_existing_gate(monkeypatch):
    entry = {'status': 'passed', 'identity_sha256': 'capture-identity', 'accepted_episodes': 1, 'hardware_validated': []}
    catalog_fixture(monkeypatch, entry=entry, legacy_available=True)
    current = admission.get_catalog({})['items'][0]
    assert current['available'] and current['validation_evidence'] == entry
    assert 'validation_target_episodes' not in current


@pytest.mark.parametrize('dependencies', [True, False])
def test_capture_options_api_projects_partial_quantity_once_without_execution(tmp_path, monkeypatch, dependencies):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation.capture import mount_capture_api
    entry = dict(identity_sha256='capture-identity', accepted_episodes=1, hardware_validated=[],
        **admission_evidence_fields(1, shortfall_reason='wall_budget_before_next_candidate'))
    catalog_fixture(monkeypatch, entry=entry, dependencies=dependencies)
    calls = []
    def catalog():
        calls.append(True)
        return admission.get_catalog({})
    service = admission.AdmissionCaptureService(SimpleNamespace(directory=tmp_path), None, catalog=catalog)
    app = FastAPI()
    mount_capture_api(app, service)
    with TestClient(app) as client:
        response = client.get('/api/capture-options')
    service.close()
    assert response.status_code == 200 and len(calls) == 1
    value = response.json()
    item = value['items'][0]
    assert item['available'] is dependencies
    assert item['validation_accepted_episodes'] == 1 and item['validation_target_episodes'] == 10
    assert item['validation_quantity_shortfall'] is True and '已验证1条成功轨迹' in item['validation_note']
    assert item['validation_status'] == ('validated_partial' if dependencies else 'missing_runtime')
    if not dependencies:
        assert item['reason'] == 'missing assets'
    assert set(item) == {'id', 'task_id', 'available', 'reason', 'backend_id', 'capture_backend', 'controls',
        'validation_status', 'validation_accepted_episodes', 'validation_target_episodes',
        'validation_quantity_shortfall', 'validation_note'}
    assert 'execution' not in item and 'validation_evidence' not in item and 'identity_sha256' not in item
    assert value['external_device_status'] == 'protocol_available_hardware_not_validated'


def test_independent_capture_admission_audits_success_without_rewriting_failed_batch(tmp_path, monkeypatch):
    import importlib.util
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1]/'scripts/validation/audit_capture_admission.py'
    spec = importlib.util.spec_from_file_location('capture_admission_audit_test', path)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    dataset = tmp_path/'seed-0/datasets/accepted'
    batch = {'status': 'failed', 'passed': False, 'target_episodes': 10, 'accepted_episodes': 1,
        'seeds': list(range(10)), 'recipe_id': 'capture', 'identity_sha256': 'identity',
        'capture_code_sha256': 'code', 'hardware_validated': [], 'policy_files': {},
        'candidates': [{'seed': 0, 'passed': True, 'returncode': 0, 'report_path': str(tmp_path/'seed-0.json'),
                        'dataset_path': str(dataset), 'dataset_sha256': 'data'},
                       {'seed': 1, 'passed': False, 'returncode': 1}], 'error': 'candidate rejected'}
    (tmp_path/'report.json').write_text(json.dumps(batch))
    (tmp_path/'seed-0.json').write_text(json.dumps({'seed': 0, 'policy_files': {}}))
    original = (tmp_path/'report.json').read_bytes()
    recipe = {'id': 'capture', 'dependencies_available': True, 'identity_sha256': 'identity',
              'execution': {'code_sha256': 'code'}}
    monkeypatch.setattr(audit, 'get_catalog', lambda _: {})
    monkeypatch.setattr(audit, 'capture_catalog', lambda _: {'items': [recipe]})
    calls = []
    def verified(child, current, data):
        calls.append(child['seed'])
        return dataset, {'dataset_sha256': 'data', 'episodes': [{'source_family_id': 'family'}],
                         'initial_object_state_sha256': 'initial'}
    monkeypatch.setattr(audit, 'verified_result', verified)
    result = audit.audit_admission(tmp_path)
    assert calls == [0] and result['status'] == 'accepted_partial' and result['accepted_episodes'] == 1
    assert result['original_batch_status'] == 'failed' and result['formal_target_episodes'] == 10
    assert (tmp_path/'report.json').read_bytes() == original
    recipe['identity_sha256'] = 'different'
    with pytest.raises(ValueError, match='Current capture identity'):
        audit.audit_admission(tmp_path)
