from copy import deepcopy
import json

import pytest

from local_platform.generation import capture_admission as admission
from local_platform.generation.acceptance import admission_evidence_fields


def test_published_maniskill_capture_evidence_matches_current_worker_sources():
    from local_platform.generation.capture_catalog import EVIDENCE
    from local_platform.generation.capture_identity import code_identity

    recipes = json.loads(EVIDENCE.read_text())['recipes']
    current = code_identity('maniskill')
    for task in ['PickCube-v1', 'PushCube-v1']:
        entry = recipes[f'maniskill.{task}.capture.v1']
        assert entry['capture_code_sha256'] == current, f'Requalify native capture for {task}'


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


def test_capture_keeps_separate_host_and_image_qualifications(monkeypatch):
    image = dict(identity_sha256='capture-identity', accepted_episodes=10,
                 hardware_validated=[], **admission_evidence_fields(10))
    host = dict(image, identity_sha256='host-identity')
    evidence = dict(host, executions={'capture-identity': image, 'stale': image})
    catalog_fixture(monkeypatch, entry=evidence)
    item = admission.get_catalog({})['items'][0]
    assert item['available'] and item['validation_evidence'] == image
    registry = {'capture-task': evidence}
    assert admission.capture_catalog.execution_evidence(registry, 'capture-task', 'host-identity') == host
    assert admission.capture_catalog.execution_evidence(registry, 'capture-task', 'stale') == host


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
def test_cloud_capture_options_api_preserves_qualified_quantity_without_execution(tmp_path, monkeypatch, dependencies):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation.capture import mount_capture_api
    entry = dict(identity_sha256='capture-identity', accepted_episodes=1, hardware_validated=[],
        **admission_evidence_fields(1, shortfall_reason='wall_budget_before_next_candidate'))
    catalog_fixture(monkeypatch, entry=entry, dependencies=dependencies)
    calls = []
    checks = [{'task_id': 'catalog-task', 'phase': 'RUNNING', 'refreshing': True}]
    def catalog():
        calls.append(True)
        return {**admission.get_catalog({}), 'checks': checks}
    service = admission.AdmissionCaptureService(
        SimpleNamespace(directory=tmp_path, cluster_execution=object()), None, catalog=catalog)
    service.catalog = catalog  # The target image/profile reader has returned this qualification.
    app = FastAPI()
    mount_capture_api(app, service)
    with TestClient(app) as client:
        response = client.get('/api/capture-options')
    service.close()
    assert response.status_code == 200 and len(calls) == 1
    value = response.json()
    assert value['checks'] == checks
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


@pytest.mark.parametrize('reason', ['missing runtime assets', 'capture identity no longer matches evidence'])
def test_local_capture_options_are_declarations_and_creation_still_checks_admission(tmp_path, monkeypatch, reason):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.generation.capture import mount_capture_api

    def unexpected_probe(*args, **kwargs):
        pytest.fail('Browsing capture controls must not inspect runtimes or asset identities')

    monkeypatch.setattr(admission.capture_catalog, 'get_catalog', unexpected_probe)
    monkeypatch.setattr(admission.capture_catalog, 'portable_recipe', unexpected_probe)
    monkeypatch.setattr(admission, 'read_json', unexpected_probe)
    generation = SimpleNamespace(catalog=unexpected_probe, catalog_snapshot=unexpected_probe)
    manager = SimpleNamespace(directory=tmp_path, compute_lock=SimpleNamespace(assert_owner=lambda: None))
    calls = []

    def strict_catalog(identifier):
        calls.append(identifier)
        return {'items': [{'id': 'maniskill.PushCube-v1.capture.v1', 'available': False, 'reason': reason}]}

    service = admission.AdmissionCaptureService(manager, generation, catalog=unexpected_probe, recipe_catalog=strict_catalog)
    app = FastAPI()
    mount_capture_api(app, service)
    with TestClient(app) as client:
        response = client.get('/api/capture-options')
        assert response.status_code == 200 and not calls
        options = response.json()
        items = {item['id']: item for item in options['items']}
        assert set(items) == {
            'maniskill.PushCube-v1.capture.v1', 'maniskill.PickCube-v1.capture.v1',
            'robotwin.stack_blocks_two.clean.capture.v1', 'portable.panda_push_cube.mujoco.capture.v1'}
        for item in items.values():
            assert not item['available'] and item['validation_status'] == 'unverified'
            assert item['preflight_required'] is True
            assert set(item) == {'id', 'task_id', 'backend_id', 'capture_backend', 'controls',
                                 'available', 'reason', 'validation_status', 'preflight_required'}
            assert item['controls'] == admission.capture_catalog.controls(item['capture_backend'])
        rejected = client.post('/api/capture-sessions', json={'recipe_id': 'maniskill.PushCube-v1.capture.v1'})
        assert rejected.status_code == 409 and rejected.json()['detail'] == reason
        assert calls == ['maniskill.PushCube-v1.capture.v1']
    service.close()
    assert not service.sessions and not list(service.root.iterdir())


@pytest.mark.parametrize('backend', ['portable', 'maniskill'])
def test_independent_capture_admission_audits_success_without_rewriting_failed_batch(tmp_path, monkeypatch, backend):
    import importlib.util
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[2]/'scripts/validation/audit_capture_admission.py'
    spec = importlib.util.spec_from_file_location('capture_admission_audit_test', path)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    dataset = tmp_path/'seed-0/datasets/accepted'
    batch = {'status': 'failed', 'passed': False, 'target_episodes': 10, 'accepted_episodes': 1,
        'seeds': list(range(10)), 'recipe_id': 'capture', 'identity_sha256': 'identity',
        'capture_code_sha256': 'code', 'hardware_validated': [], 'policy_files': {'validate_native_capture.py': 'policy'},
        'candidates': [{'seed': 0, 'passed': True, 'returncode': 0, 'report_path': str(tmp_path/'seed-0.json'),
                        'dataset_path': str(dataset), 'dataset_sha256': 'data'},
                       {'seed': 1, 'passed': False, 'returncode': 1}], 'error': 'candidate rejected'}
    (tmp_path/'report.json').write_text(json.dumps(batch))
    policy = ({'policy_files': batch['policy_files']} if backend == 'portable'
              else {'validation_policy_sha256': 'policy'})
    (tmp_path/'seed-0.json').write_text(json.dumps({'seed': 0, **policy}))
    original = (tmp_path/'report.json').read_bytes()
    recipe = {'id': 'capture', 'capture_backend': backend, 'dependencies_available': True, 'identity_sha256': 'identity',
              'execution': {'code_sha256': 'code'}}
    monkeypatch.setattr(audit, 'selected_catalog', lambda identifier, config: {'items': [recipe]})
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
