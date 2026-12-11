"""Isolated CPU jobs exercise acceptance; fixtures are not benchmark evidence."""
import copy
import sys
import time

import pytest

from local_platform.generation import catalog
from local_platform.generation_control import service as service_module
from local_platform.generation.acceptance import NATIVE_POLICY, evidence_meets_minimum
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest
from local_platform.generation.exports import lerobot_python
from local_platform.generation.export_identity import code_identity as export_code_identity
from local_platform.generation.native_validation import evidence_context, index_path, read_evidence
from tests.generation.test_generation_service import plan, submit, wait


@pytest.fixture
def validation(generation_service_setup, monkeypatch):
    service, client, recipes = generation_service_setup
    declaration = {key:value for key,value in recipes[0].items()
                   if key not in {'available','execution','identity_sha256'}}
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: [(copy.deepcopy(declaration), 'maniskill')])
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {
        'available':True, 'reason':'', 'python':sys.executable, 'versions':{}, 'source_path':''})
    monkeypatch.setattr(catalog, 'code_identity', lambda provider:'unit-provider-code')
    monkeypatch.setattr(catalog, 'provider_reads', lambda provider: {})
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    service.recipe_catalog = lambda: catalog.get_catalog(data_root=service.manager.directory)
    service.recipe_resolver = lambda key: catalog.resolve_recipe({}, key, data_root=service.manager.directory)
    worker = service_module.WORKER_SCRIPT
    worker.write_text(worker.read_text().replace("'profile':{", "'profile':{'robot_id':'unit-robot','control_mode':'joint_position',"))
    return service, client, recipes


def completed(validation, **request):
    service, client, _ = validation
    p = plan(client, purpose='NATIVE_VALIDATION', **request)
    assert p['status'] == 'READY', p
    result = submit(client, p)
    assert result.status_code == 202, result.text
    job = wait(service, result.json()['id'])
    deadline = time.monotonic() + 3
    while job['id'] in service.executing or job['id'] in service.processes:
        assert time.monotonic() < deadline
        time.sleep(.01)
    return p, job


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason='Pinned independent official LeRobot environment required')
@pytest.mark.parametrize('partial', [False, True])
def test_native_job_official_readback_admits_current_catalog_and_preserves_outcome(validation, partial):
    service, client, _ = validation
    before = evidence_context(service.manager.directory)
    p, job = completed(validation, **({'target_episodes':2,'seed':101} if partial else {}))
    assert not service.catalog()['items'][0]['available']
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 201, response.text
    record = response.json()
    assert record['acceptance_policy'] == NATIVE_POLICY
    assert record['status'] == ('accepted_partial' if partial else 'passed')
    assert record['accepted_episodes'] == 1 and record['target_episodes'] == (2 if partial else 1)
    assert record['worker_returncode'] == (1 if partial else 0)
    assert record['job_status'] == job['status']
    assert evidence_meets_minimum(record, official_mimicgen=True)
    assert service.job(job['id'])['status'] == job['status']
    assert service.job(job['id'])['error'] == job['error']
    current = service.catalog()['items'][0]
    assert current['available'] and current['validation_accepted_episodes'] == 1
    assert current['validation_quantity_shortfall'] is partial
    assert plan(client)['status'] == 'READY'
    assert evidence_context(service.manager.directory) != before
    original = read_evidence(service.manager.directory, current['id'], current['identity_sha256'])
    assert original == record
    # Simulate a crash after the immutable record but before publishing its index.
    index_path(service.manager.directory,current['id']).unlink()
    service._update(job['id'], native_validation=None)
    repeated = client.post('/api/generations/' + job['id'] + '/validation')
    assert repeated.status_code == 201 and repeated.json() == record
    assert service.job(job['id'])['native_validation']['status'] == record['status']
    assert service.catalog()['items'][0]['available']
    assert len(list((service.root/'exports').glob('*.zip'))) == 1
    # Deletion preview describes admission impact. No real user data are removed.
    preview = service.dataset_deletion_preview(job['dataset_id'])
    assert '当前原生验收准入将失效' in preview['scope']
    # Same-length corruption of the retained export is found by actual byte reads.
    archive, _ = service.training_export(record['export']['id'])
    raw = archive.read_bytes(); archive.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert read_evidence(service.manager.directory, current['id'], current['identity_sha256']) == {}
    row = service.catalog()['items'][0]
    assert not row['available'] and '验收文件' in row['reason']
    assert plan(client)['status'] == 'BLOCKED'
    if not partial:
        archive.write_bytes(raw)
        assert service.catalog()['items'][0]['available']
        before_delete = evidence_context(service.manager.directory)
        preview = service.dataset_deletion_preview(job['dataset_id'])
        service.delete_dataset(job['dataset_id'], {'confirm_dataset_id':job['dataset_id'],
            'preview_sha256':preview['preview_sha256']})
        assert not service.catalog()['items'][0]['available']
        assert evidence_context(service.manager.directory) != before_delete
        assert index_path(service.manager.directory,current['id']).exists()
        assert (service.root/'native-validation-records'/f'{job["id"]}.json').exists()


@pytest.mark.parametrize('damage', ['completion','manifest','identity','running'])
def test_inconsistent_or_changed_native_job_cannot_register_evidence(validation, monkeypatch, damage):
    service, client, _ = validation
    p, job = completed(validation)
    if damage == 'completion':
        (service._job_dir(job['id'])/'completion.json').unlink()
    elif damage == 'manifest':
        path = service.dataset_directory(job['dataset_id'])/'manifest.json'
        value = read_json(path); value['plan_sha256'] = 'different'
        value['sha256'] = digest({k:v for k,v in value.items() if k!='sha256'});atomic_json(path,value)
    elif damage == 'identity':
        monkeypatch.setattr(catalog, 'code_identity', lambda provider:'changed')
    else:
        service.executing.add(job['id'])
    try:
        response = client.post('/api/generations/' + job['id'] + '/validation')
        assert response.status_code == 409, response.text
        assert not index_path(service.manager.directory,p['recipe']['id']).exists()
        assert not (service.root/'exports').exists()
    finally:
        service.executing.discard(job['id'])


def test_dataset_generation_is_not_relabelled_as_native_acceptance(generation_service_setup):
    service, client, _ = generation_service_setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 409
    assert not (service.root/'native-validation-records').exists()


def test_official_export_failure_does_not_publish_admission(validation, monkeypatch):
    service, client, _ = validation
    p, job = completed(validation)
    def fail(*args):
        raise ValueError('official readback failure')
    monkeypatch.setattr(service,'export_training_dataset',fail)
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 409 and 'official readback failure' in response.text
    assert not index_path(service.manager.directory,p['recipe']['id']).exists()
    assert service._export_leases == {} and service._validation_jobs == set()
    assert not service.catalog()['items'][0]['available']


def fake_export(service, dataset_id, code_sha256):
    export_id = 'export-' + '1' * 32
    value = {'id': export_id, 'dataset_id': dataset_id, 'dataset_sha256': service.dataset(dataset_id)['sha256'],
             'format': 'lerobot_v3', 'extension': '.zip',
             'verification': {'verified': True, 'lerobot_version': '0.4.4', 'episodes': 1, 'frames': 2,
                              'camera_keys': ['rgb'], 'export_code_sha256': code_sha256}}
    directory = service.root / 'exports'
    directory.mkdir(exist_ok=True)
    (directory / (export_id + '.zip')).write_bytes(b'bounded-software-export-fixture')
    atomic_json(directory / (export_id + '.json'), value)
    return value


def test_identity_change_during_official_export_cannot_publish_current_admission(validation, monkeypatch):
    service, client, _ = validation
    p, job = completed(validation)
    def change_identity(dataset_id, request):
        value = fake_export(service, dataset_id, export_code_identity())
        monkeypatch.setattr(catalog,'code_identity',lambda provider:'changed-during-export')
        return value
    monkeypatch.setattr(service,'export_training_dataset',change_identity)
    response=client.post('/api/generations/'+job['id']+'/validation')
    assert response.status_code == 409
    assert not index_path(service.manager.directory,p['recipe']['id']).exists()
    assert service._export_leases == {} and service._validation_jobs == set()


@pytest.fixture
def native_record():
    return dict(acceptance_policy=NATIVE_POLICY, validation_scope='native_workbench',
                native_execution_performed=True, minimum_successful_episodes=1,
                accepted_episodes=1, target_episodes=1, target_reached=True,
                quantity_shortfall=None, status='passed',
                export={'verification': dict(verified=True, lerobot_version='0.4.4', episodes=1,
                                             frames=2, camera_keys=['rgb'], export_code_sha256='a'*64)})


@pytest.mark.parametrize('change', [
    {'accepted_episodes': 0}, {'target_episodes': 0}, {'target_reached': False}, {'target_reached': 1},
    {'validation_scope': 'diagnostic'}, {'native_execution_performed': False},
    {'minimum_successful_episodes': True}, {'minimum_successful_episodes': 1.0},
    {'export': {}}, {'export': []},
])
def test_native_policy_requires_positive_success_and_official_readback(native_record, change):
    assert evidence_meets_minimum(native_record, official_mimicgen=True)
    assert not evidence_meets_minimum({**native_record, **change}, official_mimicgen=True)


@pytest.mark.parametrize(('field', 'value'), [
    ('verified', False), ('episodes', True), ('episodes', 1.0), ('frames', True),
    ('frames', 0), ('lerobot_version', '0.4.3'), ('export_code_sha256', None),
])
def test_native_readback_rejects_each_invalid_field(native_record, field, value):
    report = native_record['export']['verification']
    if value is None:
        del report[field]
    else:
        report[field] = value
    assert not evidence_meets_minimum(native_record)


@pytest.mark.parametrize(('field', 'value'), [('actual', True), ('actual', 1.0), ('target', 2.0)])
def test_native_partial_counts_must_be_integers(native_record, field, value):
    native_record.update(status='accepted_partial', target_episodes=2, target_reached=False,
                         quantity_shortfall=dict(actual=1, target=2, reason='candidate_budget'))
    assert evidence_meets_minimum(native_record)
    native_record['quantity_shortfall'][field] = value
    assert not evidence_meets_minimum(native_record)


def test_invalid_record_shape_blocks_instead_of_reopening_legacy_evidence(tmp_path):
    root=tmp_path/'data'
    atomic_json(index_path(root,'recipe'), {'job_id':'gen-test','record_sha256':'bad'})
    atomic_json(root/'generation/native-validation-records/gen-test.json', [])
    assert read_evidence(root,'recipe') == {}


@pytest.mark.parametrize(('state_observation', 'cameras', 'accepted'), [
    ('obs__policy_state', [], True),
    ('obs__policy_state', ['rgb'], False),
    ('obs__policy_state', None, False),
    (None, [], False),
    (None, ['rgb'], True),
    (None, [None], False),
    (None, ['rgb', '  '], False),
])
def test_native_observation_evidence_matches_the_recorded_modality(native_record, state_observation, cameras, accepted):
    native_record['state_observation'] = state_observation
    native_record['export']['verification']['camera_keys'] = cameras
    assert evidence_meets_minimum(native_record) is accepted


@pytest.mark.native
@pytest.mark.skipif(not lerobot_python().is_file(), reason='Pinned independent official LeRobot environment required')
def test_published_evidence_survives_a_different_release_without_granting_it_access(validation):
    from types import SimpleNamespace
    from local_platform.generation.native_validation import release_index_path

    service, client, _ = validation
    plan_doc, job = completed(validation)
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 201
    receipt = response.json()
    recipe = plan_doc['recipe']['id']
    identity = receipt['identity_sha256']
    root = service.manager.directory
    pointer = {'job_id': job['id'], 'record_sha256': receipt['sha256']}
    atomic_json(index_path(root, recipe), {'job_id': 'other-job', 'record_sha256': 'f' * 64})

    stored = SimpleNamespace(exists=lambda p: p.is_file(), read=read_json,
        database=SimpleNamespace(native_validation_for_release=lambda target: job['id'] if target == 'old' else None))
    def hydrate(path):
        assert path.suffix != '.zip', 'Admission copied the qualified export'
        return [path] if path.is_file() else []
    files = SimpleNamespace(hydrate=hydrate, confirms=lambda path, sha: sha == receipt['export']['sha256'])
    def proof(expected, target):
        return read_evidence(root, recipe, expected, records=stored, domain_files=files,
                             published=True, release_target=target)

    assert proof(identity, 'old') == receipt
    assert not proof('f' * 64, 'new')
    atomic_json(release_index_path(root, recipe, identity), pointer)
    stored.database.native_validation_for_release = lambda _: pytest.fail('Indexed release queried historical jobs')
    assert proof(identity, 'old') == receipt
    files.confirms = lambda path, sha: False
    assert not proof(identity, 'old')
