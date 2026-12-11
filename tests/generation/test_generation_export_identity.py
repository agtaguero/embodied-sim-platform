"""Software evidence for the export identity gate; no native acceptance is produced."""
from pathlib import Path
import shutil

import pytest

from local_platform.data_assets.dataset import atomic_json
from local_platform.generation import catalog, export_identity, exports, lerobot_export
from local_platform.generation.identity import worker_code_sources
from local_platform.generation.native_validation import index_path, read_evidence
from local_platform.generation.provider_registry import code_sources as provider_sources
from tests.generation.test_generation_dataops import dataset
from tests.generation import test_generation_native_validation as native_validation_tests

validation = native_validation_tests.validation


@pytest.fixture
def export_checkout(tmp_path):
    root = tmp_path / 'checkout'
    for name in export_identity.code_sources():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(export_identity.ROOT / name, target)
    return root


def test_export_closes_its_entry_mapping_and_data_reader_without_control_or_providers():
    sources = set(export_identity.code_sources())
    assert {'local_platform/generation/lerobot_export.py', 'local_platform/generation/export_identity.py',
            'local_platform/data_assets/lerobot_schema.py', 'local_platform/data_assets/dataset.py',
            'local_platform/generation/__init__.py'} <= sources
    assert not sources & {'local_platform/generation/catalog.py', 'local_platform/generation/exports.py',
                          'local_platform/generation/worker.py', 'local_platform/generation/provider_registry.py'}
    entry = 'local_platform/generation/lerobot_export.py'
    assert entry not in worker_code_sources(export_identity.ROOT)
    assert entry not in provider_sources('maniskill_motionplanning')


@pytest.mark.parametrize('name', ['generation/lerobot_export.py', 'data_assets/lerobot_schema.py',
                                'data_assets/dataset.py', 'generation/__init__.py'])
def test_export_identity_changes_for_entry_and_transitive_dependencies(export_checkout, name):
    before = export_identity.code_identity(export_checkout)
    path = export_checkout / 'local_platform' / name
    path.write_text(path.read_text() + '\n# changed export dependency\n')
    assert export_identity.code_identity(export_checkout) != before


def test_export_identity_is_content_based_and_does_not_import_the_exporter(export_checkout, monkeypatch):
    assert export_identity.code_identity(export_checkout) == export_identity.code_identity()
    path = export_checkout / 'local_platform/generation/lerobot_export.py'
    path.write_text(path.read_text() + '\nraise RuntimeError("must never import for discovery")\n')
    assert len(export_identity.code_identity(export_checkout)) == 64


@pytest.mark.parametrize('name', ['generation/lerobot_export.py', 'data_assets/lerobot_schema.py'])
def test_catalog_export_change_invalidates_the_previous_admission(export_checkout, monkeypatch, name):
    recipe = {'id': 'fixture.export.v1', 'provider': 'fixture', 'task_id': 'task',
              'benchmark_id': 'fixture', 'method': 'EXPERT', 'robot_id': 'fixture'}
    evidence = {}
    monkeypatch.setattr(catalog, 'ROOT', export_checkout)
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: [(recipe, 'maniskill')])
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': ''})
    monkeypatch.setattr(catalog, 'code_identity', lambda provider: 'fixed-provider')
    monkeypatch.setattr(catalog, 'provider_reads', lambda provider: {})
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    initial = catalog.get_catalog(recipe_ids=[recipe['id']])['items'][0]
    evidence[recipe['id']] = {'identity_sha256': initial['identity_sha256'],
                              'status': 'passed', 'accepted_episodes': 1}
    assert catalog.get_catalog(recipe_ids=[recipe['id']])['items'][0]['available']
    path = export_checkout / 'local_platform' / name
    path.write_text(path.read_text() + '\n# changed mapping\n')
    current = catalog.get_catalog(recipe_ids=[recipe['id']])['items'][0]
    assert not current['available']
    assert current['execution']['code_sha256'] == initial['execution']['code_sha256']
    assert current['execution']['lerobot_export_code_sha256'] != initial['execution']['lerobot_export_code_sha256']
    assert current['identity_sha256'] != initial['identity_sha256']


def test_worker_rejects_frozen_code_mismatch_before_loading_official_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(lerobot_export.importlib.metadata, 'version',
                        lambda package: pytest.fail('must reject before loading official dependencies'))
    with pytest.raises(ValueError, match='代码身份已改变'):
        lerobot_export.write_and_verify(tmp_path, tmp_path / 'result', expected_code_sha256='0' * 64)


@pytest.mark.parametrize('damage', ['missing', 'different', 'changed_during_export'])
def test_export_controller_rejects_missing_stale_or_changed_worker_identity(
        generation_dataops_store, monkeypatch, damage):
    service, client = generation_dataops_store
    manifest, _, _ = dataset(service)
    monkeypatch.setattr(exports, 'lerobot_python', lambda: service.dataset_directory('example') / 'manifest.json')
    identity = export_identity.code_identity()

    def run(command, *args, **kwargs):
        position = command.index('--code-sha256')
        assert command[position + 1] == identity
        report = {'verified': True, 'dataset_sha256': manifest['sha256']}
        if damage != 'missing':
            report['export_code_sha256'] = '0' * 64 if damage == 'different' else identity
        atomic_json(Path(command[position - 1]) / 'provenance/export.json', report)
        if damage == 'changed_during_export':
            monkeypatch.setattr(export_identity, 'code_identity', lambda: '1' * 64)
        return 0

    monkeypatch.setattr(exports, '_run_lerobot', run)
    result = client.post('/api/datasets/example/exports', json={'format': 'lerobot_v3'})
    assert result.status_code == 422, result.text
    assert not list((service.root / 'exports').iterdir())
    assert service._export_leases == {}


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


@pytest.mark.parametrize('damage', ['missing', 'different', 'changed_during_export'])
def test_native_validation_does_not_publish_a_changed_export_identity(validation, monkeypatch, damage):
    service, client, _ = validation
    plan, job = native_validation_tests.completed(validation)

    def export(dataset_id, request):
        identity = plan['execution']['lerobot_export_code_sha256']
        value = fake_export(service, dataset_id, '0' * 64 if damage == 'different' else identity)
        if damage == 'missing':
            del value['verification']['export_code_sha256']
        if damage == 'changed_during_export':
            monkeypatch.setattr(catalog, 'export_code_identity', lambda root: '1' * 64)
        return value

    monkeypatch.setattr(service, 'export_training_dataset', export)
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 409, response.text
    assert not index_path(service.manager.directory, plan['recipe']['id']).exists()
    assert service._export_leases == {} and service._validation_jobs == set()


def test_retained_native_evidence_cannot_admit_after_export_code_changes(validation, monkeypatch):
    service, client, _ = validation
    plan, job = native_validation_tests.completed(validation)
    identity = plan['execution']['lerobot_export_code_sha256']
    monkeypatch.setattr(service, 'export_training_dataset', lambda dataset_id, request: fake_export(service, dataset_id, identity))
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 201, response.text
    record = response.json()
    assert record['export']['verification']['export_code_sha256'] == identity
    assert read_evidence(service.manager.directory, plan['recipe']['id']) == record
    assert service.catalog()['items'][0]['available']
    with monkeypatch.context() as changed:
        changed.setattr(catalog, 'code_identity', lambda provider: 'different-provider')
        row = service.catalog()['items'][0]
        assert row['dependencies_ready'] and not row['available']
        assert '历史验收' in row['reason'] and '不匹配' in row['reason']
        assert not row.get('validation_evidence')
        changed.setattr(catalog, 'export_code_identity', lambda root: '2' * 64)
        assert 'LeRobot 导出代码已变化' in service.catalog()['items'][0]['reason']
    monkeypatch.setattr(export_identity, 'code_identity', lambda: '1' * 64)
    assert read_evidence(service.manager.directory, plan['recipe']['id']) == {}
    row = service.catalog()['items'][0]
    assert not row['available'] and 'LeRobot 导出代码已变化' in row['reason']
    assert service.job(job['id'])['status'] == job['status']


@pytest.mark.parametrize(('damage', 'hint'), [
    ('legacy', '未记录 LeRobot 导出代码版本'),
    ('malformed_hash', '验收文件'),
    ('unverified', '验收文件'),
    ('wrong_index', '验收文件'),
    ('manifest_array', '验收文件'),
])
def test_catalog_distinguishes_legacy_readback_from_damaged_artifacts(validation, monkeypatch, damage, hint):
    from local_platform.native.content import digest
    service, client, _ = validation
    plan, job = native_validation_tests.completed(validation)
    recipe, root = plan['recipe'], service.manager.directory
    monkeypatch.setattr(service, 'export_training_dataset', lambda dataset_id, request:
                        fake_export(service, dataset_id, plan['execution']['lerobot_export_code_sha256']))
    response = client.post('/api/generations/' + job['id'] + '/validation')
    assert response.status_code == 201, response.text
    record = response.json()
    if damage == 'manifest_array':
        atomic_json(service.dataset_directory(record['dataset_id']) / 'manifest.json', [])
    else:
        verification = record['export']['verification']
        del verification['export_code_sha256']
        if damage == 'malformed_hash':
            verification['export_code_sha256'] = 'broken'
        if damage == 'unverified':
            verification['verified'] = False
        del record['sha256']
        record['sha256'] = digest(record)
        atomic_json(service.root / 'native-validation-records' / (job['id'] + '.json'), record)
        if damage != 'wrong_index':
            atomic_json(index_path(root, recipe['id']), {'job_id': job['id'], 'record_sha256': record['sha256']})
    monkeypatch.setattr(catalog, '_evidence', lambda: {
        recipe['id']: dict(status='passed', accepted_episodes=1, identity_sha256=recipe['identity_sha256'])})
    row = service.catalog()['items'][0]
    assert not row['available'] and not row['validation_evidence'] and hint in row['reason']
    assert read_evidence(root, recipe['id'], recipe['identity_sha256']) == {}


@pytest.fixture
def validation_batches(validation):
    from local_platform.data_assets.published import PublishedDatasetAssets
    from local_platform.data_assets.service import DataAssetService
    from local_platform.generation_batches.api import mount_generation_batches_api
    from local_platform.generation_batches.controls import BatchMutationGate
    from local_platform.generation_batches.service import BatchService
    from local_platform.resources.repository import ResourceRepository

    generation, client, _ = validation
    manager = generation.manager
    resources = ResourceRepository(manager.directory)
    assets = DataAssetService(manager.directory)
    published = PublishedDatasetAssets(assets, generation)
    published.start()
    batches = BatchService(manager, generation, assets, published, resources, BatchMutationGate())
    batches.start(background=False)
    mount_generation_batches_api(client.app, batches)
    try:
        yield batches
    finally:
        batches.close()
        assets.close()
        resources.close()


def test_warm_display_cannot_admit_a_changed_export_over_http(validation, validation_batches, monkeypatch):
    from tests.generation.test_generation_display import settled

    service, client, _ = validation
    frozen, job = native_validation_tests.completed(validation)
    identity = frozen['execution']['lerobot_export_code_sha256']
    monkeypatch.setattr(service, 'export_training_dataset',
                        lambda dataset_id, request: fake_export(service, dataset_id, identity))
    accepted = client.post('/api/generations/' + job['id'] + '/validation')
    assert accepted.status_code == 201, accepted.text
    url = '/api/generation-recipes?background=true'
    client.get(url)
    settled(service._catalog_snapshot)
    assert client.get(url).json()['items'][0]['available']
    request = {'recipe_id': frozen['recipe']['id']}
    ready = client.post('/api/generation-plans', json=request).json()
    assert ready['status'] == 'READY'
    child = client.post('/api/generation-plans', json={**request, 'seed': 91}).json()
    batch_request = {'name': 'strict dispatch', 'max_inflight': 1, 'members': [
        {'kind': 'generation', 'plan_id': child['id'], 'expected_sha256': child['sha256']}]}
    batch = client.post('/api/generation-batches', json=batch_request)
    assert batch.status_code == 201, batch.text
    batch_url = '/api/generation-batches/' + batch.json()['id']
    archive, _ = service.training_export(accepted.json()['export']['id'])
    original = archive.read_bytes()
    archive.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert client.get(url).json()['items'][0]['available']
    before = client.get('/api/generations').json()['items']
    rejected = client.post('/api/generations', json={'plan_id': ready['id']})
    assert rejected.status_code == 409 and rejected.json()['detail']
    blocked = client.post('/api/generation-plans', json=request)
    assert blocked.status_code == 201 and blocked.json()['status'] == 'BLOCKED'
    assert client.post(batch_url + '/start').status_code == 202
    validation_batches.tick(batch.json()['id'])
    [member] = client.get(batch_url).json()['members']
    assert member['current_job_id'] is None and member['reason']
    assert client.get('/api/generations').json()['items'] == before
    archive.write_bytes(original)
    restored = client.post('/api/generation-plans', json=request).json()
    assert restored['status'] == 'READY'
    admitted = client.post('/api/generations', json={'plan_id': restored['id']})
    assert admitted.status_code == 202, admitted.text
    assert native_validation_tests.wait(service, admitted.json()['id'])['status'] == 'succeeded'
