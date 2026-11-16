"""Dataset publication verifies sealed remote inspection without controller NPZ work."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import canonical, digest, file_identity, seal_outputs
from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.data_assets import dataset_inspection
from local_platform.execution_capacity.resources import Resources
from tests.control_plane.test_cluster_remote_runner import remote  # noqa: F401
from tests.data_assets.test_dataset_assets_bridge import published, services  # noqa: F401


@pytest.fixture
def cloud_dataset(services, remote, monkeypatch):  # noqa: F811 - imported pytest fixtures are injected by name
    generation, assets, bridge = services
    manifest = published(generation)
    directory = generation.dataset_directory(manifest['id'])
    request = dict(directory=str(directory), dataset_id=manifest['id'], manifest_sha256=manifest['sha256'],
                   implementation_sha256=dataset_inspection.code_identity())
    checked = dataset_inspection.run(request)
    runner, store = remote
    profile = ClusterProfile('dataset-cpu', 'image@sha256:' + 'a' * 64, ('dataset.inspect',), Resources(1, 512, 0, 1024))
    runner.configuration.profiles = {profile.id: profile}
    executor = runner.executor
    submit = executor.submit
    calls = []

    def worker(scope, run_id, **kwargs):
        assert not assets.repository.db.in_transaction, 'No metadata transaction may span remote execution'
        assert kwargs['handler'] == 'dataset.inspect'
        invocation = kwargs['payload']['invocation']
        assert invocation['request']['directory'] == {'$input': 'dataset'}
        calls.append(kwargs)
        attempt = submit(scope, run_id, **kwargs)
        identity = {key: attempt[key] for key in ('scope', 'run_id', 'attempt_id', 'fencing_token', 'pod_uid')}
        output = Path(runner.configuration.controller_output_root) / 'attempts' / attempt['attempt_id']
        output = output.joinpath(*(str(identity[key]) for key in ('scope', 'run_id', 'attempt_id', 'pod_uid')))
        (output / 'inspection.json').write_bytes(canonical({'ok': True, 'result': checked}))
        (output / 'artifact-manifest.json').unlink()
        sealed = seal_outputs(output, identity, max_bytes=1024**2)
        (output / 'artifact-manifest.json').write_bytes(canonical(sealed))
        attempt['result']['artifacts'] = {'schema': 'sim-platform-artifact-reference.v1', 'path': 'artifact-manifest.json',
            **file_identity(output / 'artifact-manifest.json'), 'manifest_sha256': sealed['sha256'], 'file_count': len(sealed['files'])}
        attempt['result_sha256'] = digest(attempt['result'])
        attempt['envelope'].update(profile_id=profile.id, profile_sha256=profile.sha256, image_digest=profile.image)
        return attempt

    executor.submit = worker
    executor.resolve_profile = lambda route, handler: runner.configuration.profiles[profile.id]
    cluster = SimpleNamespace(executor=executor, profile_for=lambda handler, route: executor.resolve_profile(route, handler))
    monkeypatch.setattr(generation.manager, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr(generation.manager.compute_lock, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr('numpy.load', lambda *a, **k: pytest.fail('Controller must never decompress dataset arrays'))
    return generation, assets, bridge, manifest, calls, runner


def test_cloud_publication_and_refresh_reuse_verified_metadata_without_npz_work(cloud_dataset):
    generation, assets, bridge, manifest, calls, runner = cloud_dataset
    linked = bridge.ensure_published(manifest)
    assert len(calls) == 1
    assert not list((Path(runner.configuration.controller_input_root) / 'bundles').iterdir())
    with assets.repository.transaction() as db:
        bridge.require_available(db, linked['version_id'])
    assert len(calls) == 1
    assert bridge.check(linked['version_id'])['integrity'] == 'PASSED'
    assert len(calls) == 2
    assert assets.version(linked['version_id'])['descriptor']['files']
    assert generation.dataset_directory(manifest['id']).exists()


@pytest.mark.parametrize('change', ['profile', 'bytes', 'receipt'])
def test_cloud_inspection_fails_closed_on_changed_profile_data_or_receipt(cloud_dataset, change):
    generation, assets, bridge, manifest, calls, runner = cloud_dataset
    linked = bridge.ensure_published(manifest)
    if change == 'profile':
        profile = runner.configuration.profiles['dataset-cpu']
        runner.configuration.profiles[profile.id] = replace(profile, resources=Resources(2, 512, 0, 1024))
    elif change == 'bytes':
        (generation.dataset_directory(manifest['id']) / 'episodes/episode-one.npz').write_bytes(b'tampered')
    else:
        runner.executor.store.rows[0]['envelope']['profile_sha256'] = 'b' * 64
    with assets.repository.transaction() as db:
        bridge.refresh(db, version_id=linked['version_id'])
        state = db.execute('SELECT current_state FROM managed_bindings WHERE version_id=?', (linked['version_id'],)).fetchone()[0]
    assert 'FAILED' in state
    assert len(calls) == 1


def test_remote_inspection_is_rejected_inside_metadata_transaction(cloud_dataset):
    _, assets, bridge, manifest, calls, _ = cloud_dataset
    with assets.repository.transaction():
        with pytest.raises(RuntimeError, match='metadata transaction'):
            bridge._remote_inspect(manifest['id'], manifest['sha256'])
    assert not calls


def test_fixed_dataset_inspector_rejects_wrong_code_and_corrupt_arrays(services):  # noqa: F811 - imported pytest fixture
    generation, _, _ = services
    manifest = published(generation)
    directory = generation.dataset_directory(manifest['id'])
    request = dict(directory=str(directory), dataset_id=manifest['id'], manifest_sha256=manifest['sha256'],
                   implementation_sha256=dataset_inspection.code_identity())
    assert dataset_inspection.run(request)['manifest'] == manifest
    with pytest.raises(ValueError, match='code differs'):
        dataset_inspection.run(dict(request, implementation_sha256='0' * 64))
    (directory / 'episodes/episode-one.npz').write_bytes(b'broken')
    with pytest.raises(ValueError):
        dataset_inspection.run(request)
