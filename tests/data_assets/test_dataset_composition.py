"""Synthetic unit inputs exercise CPU composition; native acceptance is separate."""
from pathlib import Path
import shutil
import time

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.composition import DatasetCompositionService
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.data_assets.dataset import atomic_json, iter_episodes, publish_dataset, read_json, read_manifest, write_episode
from local_platform.native.content import digest
from local_platform.generation_control.service import GenerationService


@pytest.fixture
def services(tmp_path, execution_capacity):
    class Manager:
        directory = tmp_path / 'data'
        compute_lock = execution_capacity
    generation = GenerationService(Manager(), lambda: [])
    assets = DataAssetService(tmp_path / 'assets')
    bridge = PublishedDatasetAssets(assets, generation)
    bridge.start()
    composition = DatasetCompositionService(assets, bridge)
    yield generation, assets, bridge, composition
    composition.close()
    assets.close()


def parent(services, name='one', *, value=1., split='TRAIN', profile=None, native=True, family=None, native_task=None):
    generation, assets, bridge, _ = services
    job_id, dataset_id, plan_id = 'job-' + name, 'dataset-' + name, 'plan-' + name
    arrays = {'obs__qpos': np.full((3, 2), value, np.float32), 'command__joint': np.ones((2, 2), np.float32),
              'rewards': np.array([0., 1.]), 'terminated': np.array([False, True]),
              'truncated': np.array([False, False]), 'sim_time_ns': np.array([0, 10, 20], np.int64)}
    metadata = {'task_id': 'unit-task', 'profile': profile or {'robot_id': 'panda', 'control_mode': 'joint_position'},
                'provenance': {'provider': 'synthetic-unit'}, 'quality': {'accepted': True, 'native_success': True},
                'source_family_id': family or 'family-' + name, 'split': split}
    if native_task:
        metadata['provenance'].update(resource_refs={'task': {'version_id': native_task}}, task_identity_sha256=native_task)
    job_directory = generation._job_dir(job_id)
    path = write_episode(job_directory, 'candidate-000000', arrays, metadata)
    plan = {'id': plan_id, 'request': {'split': split}, 'recipe': {'task_id': 'unit-task'}}
    plan['sha256'] = digest(plan)
    atomic_json(generation._resource('plans', plan_id), plan)
    atomic_json(job_directory / 'candidates.json', [{'candidate_id': 'candidate-000000', 'status': 'accepted', 'episode_path': path}])
    atomic_json(generation._resource('jobs', job_id), {'id': job_id, 'plan_id': plan_id, 'status': 'succeeded', 'dataset_id': dataset_id, 'created_at': '2026-01-01'})
    manifest = publish_dataset(job_directory, generation.datasets, {
        'id': dataset_id, 'generation_id': job_id if native else None, 'created_at': '2026-01-01', 'status': 'READY',
        'task_id': 'unit-task', 'split': split, 'plan_sha256': plan['sha256'], 'native_success_verified': native,
        'quality_origin': 'native_generation' if native else 'imported_claim_structurally_validated'}, [path])
    binding = bridge.ensure_published(manifest)
    return binding, arrays


def spec(*bindings):
    return {'name': '组合示范', 'selections': [{'version_id': item['version_id']} for item in bindings]}


def publish(services, request, key='publish-one'):
    service = services[-1]
    preview = service.preview(request)
    operation = service.publish(dict(request, preview_sha256=preview['preview_sha256']), key)
    service._execute(operation['id'])
    return service.operation(operation['id'])


def test_dedup_sources_parent_chain_and_lossless_hdf5(services):
    generation, assets, _, composition = services
    one, original = parent(services)
    two, _ = parent(services, 'two', value=2.)
    duplicate, _ = parent(services, 'duplicate')
    request = spec(one, two, one, duplicate)
    preview = composition.preview(request)
    assert (preview['selected_episodes'], preview['unique_episodes'], preview['duplicate_episodes'], preview['independent_sources']) == (4, 2, 2, 2)
    operation = publish(services, request)
    assert operation['status'] == 'READY', operation
    manifest = generation.dataset(operation['dataset_id'])
    assert manifest['generation_id'] is None
    version = assets.version(operation['version_id'])
    assert version['descriptor']['process']['kind'] == 'COMPOSITION'
    assert set(version['descriptor']['process']['parent_version_ids']) == {one['version_id'], two['version_id'], duplicate['version_id']}
    assert version['descriptor']['lineage']['family_ids'] == ['family-duplicate', 'family-one', 'family-two']
    assert sum(len(item['sources']) for item in manifest['composition']['episodes']) == 4
    metadata, arrays = next(iter_episodes(generation.dataset_directory(manifest['id'])))
    for key in original:
        np.testing.assert_array_equal(arrays[key], original[key])
    from local_platform.generation.exports import write_hdf5
    import h5py
    target = generation.root / 'output.hdf5'
    write_hdf5(generation.dataset_directory(manifest['id']), target, {'format': 'native_hdf5'})
    with h5py.File(target) as output:
        for key in original:
            np.testing.assert_array_equal(output['data/demo_0'][key][:], original[key])
    assert not any(composition.root.glob('composition-*/episodes-staging'))
    assert not list(generation.datasets.glob('.*.partial'))
    assert any(item['kind'] == 'DERIVED_VERSION' for item in assets.references(one['version_id'])['items'])
    with pytest.raises(HTTPException):
        assets.archive(one['version_id'], {'archived': True})
    # An already composed dataset is a valid parent with its inherited proof chain.
    next_preview = composition.preview(spec({'version_id': operation['version_id']}, one))
    assert next_preview['unique_episodes'] == 2


@pytest.mark.parametrize('change', ['profile', 'split', 'structure', 'task'])
def test_incompatible_inputs_rejected(services, change):
    one, _ = parent(services)
    kwargs = {'value': 2.}
    if change == 'profile': kwargs['profile'] = {'robot_id': 'different', 'control_mode': 'joint_position'}
    if change == 'split': kwargs['split'] = 'DEV'
    two, _ = parent(services, 'two', **kwargs)
    if change in {'structure', 'task'}:
        # Exercise worker incompatibility with a fully self-consistent source and native ledger.
        generation, _, _, _ = services
        directory = generation.dataset_directory(two['dataset_id'])
        original = read_json(directory / 'episodes/candidate-000000.json')
        _, arrays = next(iter_episodes(directory))
        if change == 'structure': arrays['obs__qpos'] = np.zeros((3, 3), np.float32)
        if change == 'task': original['task_id'] = 'other-task'
        staging = generation.root / 'changed'
        path = write_episode(staging, 'candidate-000000', arrays, original)
        # Frozen managed descriptors deliberately prevent replacing the parent in place;
        # worker scan is tested separately for schema-only incompatibilities below.
        from local_platform.data_assets.composition_worker import scan
        request = services[-1].preview(spec(one, two))
        parent_manifest = read_manifest(directory)
        shutil.copyfile(staging / path, directory / path)
        shutil.copyfile(staging / 'episodes/candidate-000000.npz', directory / 'episodes/candidate-000000.npz')
        metadata = read_json(directory / path)
        parent_manifest['episodes'][0]['sha256'] = metadata['sha256']
        parent_manifest['task_id'] = metadata['task_id']
        parent_manifest['sha256'] = digest({k: v for k, v in parent_manifest.items() if k != 'sha256'})
        atomic_json(directory / 'manifest.json', parent_manifest)
        request['parents'][1]['manifest_sha256'] = parent_manifest['sha256']
        with pytest.raises(ValueError, match='相同任务'):
            scan(dict(request, dataset_root=str(generation.datasets)))
    else:
        with pytest.raises(HTTPException):
            services[-1].preview(spec(one, two))


@pytest.mark.parametrize('change', ['import', 'fabricated_success', 'ledger', 'source_bytes'])
def test_missing_or_forged_native_evidence_rejected(services, change):
    generation, _, _, composition = services
    one, _ = parent(services, native=change not in {'import', 'fabricated_success'})
    if change == 'fabricated_success':
        directory = generation.dataset_directory(one['dataset_id'])
        manifest = read_manifest(directory)
        manifest['native_success_verified'] = True
        manifest['sha256'] = digest({k: v for k, v in manifest.items() if k != 'sha256'})
        atomic_json(directory / 'manifest.json', manifest)
    if change == 'ledger': atomic_json(generation._job_dir('job-one') / 'candidates.json', [])
    if change == 'source_bytes': (generation.dataset_directory(one['dataset_id']) / 'episodes/candidate-000000.npz').write_bytes(b'changed')
    with pytest.raises(HTTPException): composition.preview(spec(one))
    assert not list(services[1].repository.db.execute("SELECT * FROM external_references WHERE owner_kind='DATASET_COMPOSITION_PREVIEW'"))


def test_freeze_idempotency_and_active_reference(services):
    generation, assets, _, composition = services
    one, _ = parent(services)
    request = spec(one)
    preview = composition.preview(request)
    payload = dict(request, preview_sha256=preview['preview_sha256'])
    operation = composition.publish(payload, 'same')
    assert composition.publish(payload, 'same') == operation
    with pytest.raises(HTTPException): composition.publish(dict(payload, name='changed'), 'same')
    assert assets.references(one['version_id'])['items'][0]['kind'] == 'DATASET_COMPOSITION'
    assert not generation.dataset_deletion_preview(one['dataset_id'])['can_delete']
    with pytest.raises(HTTPException): assets.archive(one['version_id'], {'archived': True})
    with pytest.raises(HTTPException): composition.publish(dict(payload, preview_sha256='0' * 64), 'different')
    composition._execute(operation['id'])
    assert composition.publish(payload, 'same')['status'] == 'READY'


def test_atomic_publication_recovery_and_original_arrays_can_be_pruned(services, monkeypatch):
    generation, assets, bridge, composition = services
    one, _ = parent(services)
    # Platform cleanup keeps original metadata and published arrays; worker copies may be removed.
    (generation._job_dir('job-one') / 'episodes/candidate-000000.npz').unlink()
    request = spec(one)
    preview = composition.preview(request)
    operation = composition.publish(dict(request, preview_sha256=preview['preview_sha256']), 'recover')
    original = bridge.ensure_published
    monkeypatch.setattr(bridge, 'ensure_published', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('DB fault')))
    composition._execute(operation['id'])
    assert composition.operation(operation['id'])['status'] == 'PUBLISHING'
    first = read_manifest(generation.dataset_directory(operation['dataset_id']))
    assert not generation.dataset_deletion_preview(operation['dataset_id'])['can_delete']
    assert not generation.dataset_deletion_preview(one['dataset_id'])['can_delete']
    monkeypatch.setattr(bridge, 'ensure_published', original)
    composition.start()
    for _ in range(100):
        result = composition.operation(operation['id'])
        if result['status'] == 'READY': break
        time.sleep(.05)
    assert result['status'] == 'READY', result
    assert read_manifest(generation.dataset_directory(operation['dataset_id'])) == first
    assert assets.version(result['version_id'])['availability'] == 'AVAILABLE'


def test_preview_reader_protects_archive_and_deletion(services, monkeypatch):
    generation, assets, _, composition = services
    one, _ = parent(services)
    original = composition._worker
    def inspect(*args):
        assert not generation.dataset_deletion_preview(one['dataset_id'])['can_delete']
        with pytest.raises(HTTPException): assets.archive(one['version_id'], {'archived': True})
        return original(*args)
    monkeypatch.setattr(composition, '_worker', inspect)
    composition.preview(spec(one))
    assert assets.references(one['version_id'])['items'] == []


def test_composition_keeps_cpu_lease_through_worker_and_publication(services, monkeypatch):
    from local_platform.data_assets import composition as module
    _, _, bridge, composition = services
    one, _ = parent(services)
    composition.capacity.configure(task_cpu_slots=2)
    popen, ensure_published = module.SupervisedProcess, bridge.ensure_published
    launches, publications = [], []
    def inspect(*args, **kwargs):
        active = composition.capacity.snapshot()['active']
        assert len(active) == 1 and active[0]['cpu_slots'] == 2
        assert active[0]['mode'] == 'cpu_shared'
        assert kwargs['env']['OMP_NUM_THREADS'] == '2' and kwargs['env']['CUDA_VISIBLE_DEVICES'] == ''
        assert len(kwargs['pass_fds']) == 2
        launches.append(active[0]['scope'])
        return popen(*args, **kwargs)
    def publish_with_lease(*args, **kwargs):
        active = composition.capacity.snapshot()['active']
        assert len(active) == 1 and active[0]['scope'] == 'dataset_composition'
        publications.append(active[0]['id'])
        return ensure_published(*args, **kwargs)
    monkeypatch.setattr(module, 'SupervisedProcess', inspect)
    monkeypatch.setattr(bridge, 'ensure_published', publish_with_lease)
    operation = publish(services, spec(one))
    assert operation['status'] == 'READY' and publications
    assert set(launches) == {'composition_preview', 'dataset_composition'}
    assert not composition.capacity.snapshot()['active']


def test_preview_cleanup_failure_retains_inputs_and_parent_pins_until_close(services, monkeypatch):
    from local_platform.data_assets import composition as module
    _, assets, _, composition = services
    one, _ = parent(services)
    original = module.reap_process

    def failed_reap(process):
        raise RuntimeError('controlled preview cleanup failure')

    monkeypatch.setattr(module, 'reap_process', failed_reap)
    with pytest.raises(RuntimeError, match='preview cleanup failure'):
        composition.preview(spec(one))
    assert composition.processes and composition.pending_scratch and composition.pending_previews
    assert all(path.exists() for path in composition.pending_scratch.values())
    assert assets.references(one['version_id'])['items']
    with pytest.raises(RuntimeError, match='preview cleanup failure'):
        composition.close()
    monkeypatch.setattr(module, 'reap_process', original)
    composition.close()
    assert not composition.processes and not composition.pending_leases
    assert not composition.pending_scratch and not composition.pending_previews
    assert not list(composition.root.glob('preview-*'))
    assert not assets.references(one['version_id'])['items']


def test_preview_post_spawn_failure_retains_process_and_inputs_for_close(services, monkeypatch):
    from local_platform.data_assets import composition as module
    _, assets, _, composition = services
    one, _ = parent(services)
    original = module.SupervisedProcess

    def fail_after_start(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('controlled post-spawn failure')

    monkeypatch.setattr(module, 'SupervisedProcess', fail_after_start)
    with pytest.raises(RuntimeError):
        composition.preview(spec(one))
    assert composition.processes and composition.pending_scratch and composition.pending_leases
    assert assets.references(one['version_id'])['items']
    composition.close()
    assert not composition.processes and not composition.pending_scratch and not composition.pending_leases
    assert not assets.references(one['version_id'])['items']


def test_http_strict_inputs_preview_and_publish(services):
    one, _ = parent(services)
    app = FastAPI()
    mount_data_assets_api(app, services[1])
    with TestClient(app) as client:
        request = spec(one)
        assert client.post('/api/data-asset-compositions/preview', json=dict(request, dataset_root='/tmp')).status_code == 422
        preview = client.post('/api/data-asset-compositions/preview', json=request)
        assert preview.status_code == 200, preview.text
        payload = dict(request, preview_sha256=preview.json()['preview_sha256'])
        assert client.post('/api/data-asset-compositions', json=payload).status_code == 422
        response = client.post('/api/data-asset-compositions', json=payload, headers={'Idempotency-Key': 'http'})
        assert response.status_code == 202, response.text
        assert client.get('/api/data-asset-compositions/' + response.json()['id']).json()['status'] == 'QUEUED'


def test_pending_input_change_fails_without_output_or_leaked_references(services):
    generation, assets, _, composition = services
    one, _ = parent(services)
    request = spec(one)
    preview = composition.preview(request)
    operation = composition.publish(dict(request, preview_sha256=preview['preview_sha256']), 'change')
    (generation.dataset_directory(one['dataset_id']) / 'episodes/candidate-000000.npz').write_bytes(b'changed after freeze')
    composition._execute(operation['id'])
    result = composition.operation(operation['id'])
    assert result['status'] == 'FAILED'
    assert not (generation.datasets / result['dataset_id']).exists()
    assert assets.references(one['version_id'])['items'] == []
    assert not list(composition.root.glob('composition-*'))


def test_selected_episode_budget_and_separate_dispatcher_lease(services):
    one, _ = parent(services)
    request = {'name': 'over budget', 'selections': [
        {'version_id': one['version_id'], 'episode_ids': ['candidate-000000'] * 256},
        {'version_id': one['version_id'], 'episode_ids': ['candidate-000000']}]}
    with pytest.raises(HTTPException, match='256'):
        services[-1].preview(request)
    assert services[1].references(one['version_id'])['items'] == []
    services[-1].start()
    other = DatasetCompositionService(services[1], services[2])
    try:
        with pytest.raises(RuntimeError, match='dispatcher'):
            other.start()
    finally:
        other.close()


def test_fixed_task_identity_is_stricter_than_generic_recipe_id(services):
    one, _ = parent(services, native_task='task-v1')
    two, _ = parent(services, 'two', value=2., native_task='task-v2')
    with pytest.raises(HTTPException, match='相同任务'):
        services[-1].preview(spec(one, two))


def test_nested_composition_retains_per_episode_ancestral_families(services):
    one, _ = parent(services, family='family-a')
    two, _ = parent(services, 'two', family='family-b')
    child = publish(services, spec(one, two), 'first')
    binding = {'version_id': child['version_id']}
    grandchild = publish(services, spec(binding), 'second')
    assert services[1].version(grandchild['version_id'])['descriptor']['lineage']['family_ids'] == ['family-a', 'family-b']
    other, _ = parent(services, 'other', family='family-b', value=2.)
    preview = services[-1].preview(spec(binding, other))
    assert preview['unique_episodes'] == 2
    assert preview['independent_sources'] == 1


@pytest.mark.parametrize('interrupted_phase', ['queued', 'published'])
def test_new_service_reopens_durable_operation_and_parent_locks(services, monkeypatch, interrupted_phase):
    generation, assets, bridge, composition = services
    one, _ = parent(services)
    request = spec(one)
    preview = composition.preview(request)
    operation = composition.publish(dict(request, preview_sha256=preview['preview_sha256']), 'restart')
    if interrupted_phase == 'published':
        with monkeypatch.context() as patch:
            patch.setattr(bridge, 'ensure_published', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('association fault')))
            composition._execute(operation['id'])
        assert composition.operation(operation['id'])['status'] == 'PUBLISHING'
    database_dir = Path(assets.repository.db.execute('PRAGMA database_list').fetchone()[2]).parent
    composition.close(); assets.close()
    reopened = DataAssetService(database_dir)
    new_bridge = PublishedDatasetAssets(reopened, generation)
    new_bridge.start()
    restarted = DatasetCompositionService(reopened, new_bridge)
    try:
        assert reopened.references(one['version_id'])['items'][0]['kind'] == 'DATASET_COMPOSITION'
        restarted.start()
        for _ in range(100):
            result = restarted.operation(operation['id'])
            if result['status'] == 'READY': break
            time.sleep(.05)
        assert result['status'] == 'READY', result
        assert reopened.version(result['version_id'])['availability'] == 'AVAILABLE'
        assert reopened.references(one['version_id'])['items'][0]['kind'] == 'DERIVED_VERSION'
    finally:
        restarted.close(); reopened.close()
