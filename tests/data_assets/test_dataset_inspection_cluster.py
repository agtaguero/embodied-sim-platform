"""Dataset publication verifies sealed remote inspection without controller NPZ work."""
from dataclasses import replace
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from local_platform.cluster_execution.artifacts import canonical, digest, file_identity, seal_outputs
from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_pod.handlers import run_cli
from local_platform.data_assets import dataset_inspection
from local_platform.data_assets.api import mount_data_assets_api
from local_platform.execution_capacity.resources import Resources
from local_platform.execution_errors import AdmissionPaused, QueueFull, UploadTooLarge
from tests.control_plane.test_cluster_remote_runner import remote  # noqa: F401
from tests.data_assets.test_dataset_assets_bridge import published, services  # noqa: F401


@pytest.fixture
def cloud_dataset(services, remote, monkeypatch):  # noqa: F811 - imported pytest fixtures are injected by name
    generation, assets, bridge = services
    manifest = published(generation)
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
        staged = Path(runner.configuration.controller_input_root) / kwargs['payload']['input_subdirectory'] / 'files/dataset'
        context = SimpleNamespace(output=output, environment={}, runtime_root=Path(__file__).resolve().parents[2],
                                  log_bytes=1024**2, check=lambda: None)
        try:
            run_cli('dataset.inspect', {'request': dict(invocation['request'], directory=str(staged)),
                                        'result_path': str(output / 'inspection.json')}, context)
        except RuntimeError as exc:
            attempt.update(state='failed', last_error=str(exc))
            return attempt
        (output / 'artifact-manifest.json').unlink()
        sealed = seal_outputs(output, identity, max_bytes=1024**2)
        (output / 'artifact-manifest.json').write_bytes(canonical(sealed))
        attempt['result']['artifacts'] = {'schema': 'sim-platform-artifact-reference.v1', 'path': 'artifact-manifest.json',
            **file_identity(output / 'artifact-manifest.json'), 'manifest_sha256': sealed['sha256'], 'file_count': len(sealed['files'])}
        attempt['result_sha256'] = digest(attempt['result'])
        current = runner.configuration.profiles[profile.id]
        attempt['envelope'].update(profile_id=current.id, profile_sha256=current.sha256, image_digest=current.image)
        return attempt

    executor.submit = worker
    executor.resolve_profile = lambda route, handler: runner.configuration.profiles[profile.id]
    cluster = SimpleNamespace(executor=executor, profile_for=lambda handler, route: executor.resolve_profile(route, handler))
    monkeypatch.setattr(generation.manager, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr(generation.manager.compute_lock, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr('numpy.load', lambda *a, **k: pytest.fail('Controller must never decompress dataset arrays'))
    return generation, assets, bridge, manifest, calls, runner


@pytest.mark.parametrize("change", [
    "missing-array", "no-files", "extra", "metadata", "profile", "format", "family", "split",
    "alias", "unrelated", "missing-source", "index-bytes", "wrong-length", "wrong-body", "wrong-files",
    "foreign-source", "bad-size-type", "lost-format", "foreign-path", "foreign-field",
])
def test_incomplete_inspection_cannot_create_a_managed_binding(cloud_dataset, monkeypatch, change):
    generation, assets, bridge, manifest, calls, _ = cloud_dataset
    original = run_cli

    def incomplete(handler, invocation, context):
        # Model a worker returning an internally incomplete report *before* transport sealing.
        original(handler, invocation, context)
        path = Path(invocation["result_path"])
        report = json.loads(path.read_bytes())
        result = report["result"]
        files, metadata, families = (result[key] for key in ("files", "metadata", "families"))
        declared = manifest["episodes"][0]["source_family_id"]
        if change == "missing-array":
            files.pop()
        elif change == "no-files":
            files.clear()
        elif change == "extra":
            files.append(files[-1])
        elif change == "metadata":
            metadata.clear()
        elif change == "profile":
            metadata[0]["profile"]["robot_id"] = "wrong"
        elif change == "format":
            files[-1]["format"] = "local-generation-episode.v1"
        elif change == "family":
            families.pop(declared)
        elif change == "split":
            families[declared] = "TEST"
        elif change == "alias":
            families.pop("file-sha256-" + files[-1]["sha256"])
        elif change == "unrelated":
            families["unrelated"] = manifest["split"]
        elif change == "missing-source":
            families.pop(next(k for k in families if k.startswith("source-") and k != declared))
        elif change == "index-bytes":
            metadata[0]["array_sha256"] = "a" * 64
        elif change == "wrong-length":
            metadata[0]["size_bytes"] += 1
        elif change == "wrong-body":
            report["result"] = []
        elif change == "wrong-files":
            result["files"] = {}
        elif change == "foreign-source":
            families["source-" + "f" * 64] = manifest["split"]
        elif change == "bad-size-type":
            files[-1]["size_bytes"] = float(files[-1]["size_bytes"])
        elif change == "lost-format":
            del files[-1]["format"]
        elif change == "foreign-path":
            files[-1]["path"] = "episodes/other.npz"
        elif change == "foreign-field":
            files[-1]["worker_internal"] = "private detail"
        path.write_bytes(canonical(report))

    monkeypatch.setattr(__name__ + ".run_cli", incomplete)
    before = generation._families()
    with pytest.raises(HTTPException) as refused:
        bridge.ensure_published(manifest)
    assert refused.value.status_code == 409 and len(calls) == 1
    assert generation._families() == before
    with assets.repository.lock:
        assert not assets.repository.db.execute(
            "SELECT 1 FROM managed_bindings WHERE dataset_id=?", (manifest["id"],)
        ).fetchone()


@pytest.mark.parametrize("which", ["array", "json", "request", "report"])
def test_remote_inspection_rechecked_before_commit(cloud_dataset, monkeypatch, which):
    generation, assets, bridge, manifest, calls, runner = cloud_dataset
    original = bridge._associate_inspection
    before = generation._families()
    directory = generation.dataset_directory(manifest["id"])

    def changed(manifest, state, inspection, **kwargs):
        if which in ("array", "json"):
            path = directory / ("episodes/episode-one." + ("npz" if which == "array" else "json"))
            path.write_bytes(b"changed since worker inspection")
        elif which == "request":
            attempt_id = state["remote_inspection"]["attempt_id"]
            request = runner.executor.store.get(attempt_id)["envelope"]["payload"]["invocation"]["request"]
            request["dataset_id"] = "other"
        else:
            inspection[3]["other"] = manifest["split"]
        return original(manifest, state, inspection, **kwargs)

    monkeypatch.setattr(bridge, "_associate_inspection", changed)
    with pytest.raises(HTTPException) as refused:
        bridge.ensure_published(manifest)
    assert refused.value.status_code == 409 and len(calls) == 1
    assert not bridge.active_checks and generation._families() == before
    with assets.repository.lock:
        assert not assets.repository.db.execute("SELECT 1 FROM managed_bindings").fetchone()


def test_binding_reads_each_array_once_per_verification_boundary(cloud_dataset, monkeypatch):
    from local_platform.cluster_execution import artifacts

    generation, assets, bridge, manifest, calls, _ = cloud_dataset
    directory = generation.dataset_directory(manifest["id"])
    reads = []

    def count(path):
        if path.suffix == ".npz" and directory in path.parents:
            reads.append(assets.repository.db.in_transaction)
        return file_identity(path)

    monkeypatch.setattr(artifacts, "file_identity", count)
    linked = bridge.ensure_published(manifest)
    assert linked["version_id"] and len(calls) == 1
    # Revalidate at the commit boundary. A sealed receipt already does this.
    assert reads == [False, True]


def test_cloud_publication_and_refresh_reuse_verified_metadata_without_npz_work(cloud_dataset, monkeypatch):
    generation, assets, bridge, manifest, calls, runner = cloud_dataset
    linked = bridge.ensure_published(manifest)
    assert len(calls) == 1
    checked, receipt = bridge.validation_inspection(manifest['id'], manifest['sha256'], 'registration-1')
    assert checked[0] == manifest and receipt['attempt_id']
    assert len(calls) == 1
    with monkeypatch.context() as patch:
        patch.setattr(assets, 'dataset_assets', None)
        archived = assets.archive(linked['version_id'], {'archived': True})
        assert archived['remote_inspection'] == receipt
    assert not assets.archive(linked['version_id'], {'archived': False})['archived']
    assert not list((Path(runner.configuration.controller_input_root) / 'bundles').iterdir())
    with assets.repository.transaction() as db:
        assets.require_available(db, linked['version_id'])
    assert len(calls) == 1
    assert bridge.check(linked['version_id'])['integrity'] == 'PASSED'
    assert len(calls) == 2
    assert assets.version(linked['version_id'])['descriptor']['files']
    assert generation.dataset_directory(manifest['id']).exists()


@pytest.mark.parametrize('change', ['profile', 'image', 'code', 'bytes', 'receipt'])
def test_cloud_inspection_fails_closed_on_changed_profile_data_or_receipt(cloud_dataset, monkeypatch, change):
    generation, assets, bridge, manifest, calls, runner = cloud_dataset
    linked = bridge.ensure_published(manifest)
    version = linked['version_id']
    previous = assets.version(version)['last_integrity_check']
    current_identity = dataset_inspection.code_identity
    if change in ('profile', 'image'):
        profile = runner.configuration.profiles['dataset-cpu']
        if change == 'profile':
            runner.configuration.profiles[profile.id] = replace(profile, resources=Resources(2, 512, 0, 1024))
        else:
            runner.configuration.profiles[profile.id] = replace(profile, image='image@sha256:' + 'c' * 64)
    elif change == 'code':
        monkeypatch.setattr(dataset_inspection, 'code_identity', lambda: 'd' * 64)
    elif change == 'bytes':
        (generation.dataset_directory(manifest['id']) / 'episodes/episode-one.npz').write_bytes(b'tampered')
    else:
        runner.executor.store.rows[0]['envelope']['profile_sha256'] = 'b' * 64
    reference = {'owner_kind': 'EXTERNAL_CONSUMER', 'owner_id': 'training'}
    with pytest.raises(HTTPException) as blocked:
        assets.add_reference(version, reference)
    assert blocked.value.status_code == 409
    assert not assets.references(version)['items']
    state = assets.version(version)
    with pytest.raises(HTTPException, match='409'):
        assets.derive(linked['asset_id'], {'parent_version_ids': [version], 'process_kind': 'CONVERSION'})
    assert len(assets.asset(linked['asset_id'])['versions']) == 1
    assert len(calls) == 1
    assert assets.version(version)['last_integrity_check'] == previous
    if change in ('profile', 'image', 'code'):
        assert state['availability'] == 'UNKNOWN'
        assert state['integrity'] == state['readability'] == 'NOT_CHECKED'
        assert state['remote_inspection'] == previous['remote_inspection']
        assert '重新核验' in blocked.value.detail
        if change == 'code':
            with pytest.raises(HTTPException) as outdated_worker:
                bridge.check(version)
            assert outdated_worker.value.status_code == 503
            assert assets.version(version)['last_integrity_check'] == previous
            monkeypatch.setattr(dataset_inspection, 'code_identity', current_identity)
        assert bridge.check(version)['availability'] == 'AVAILABLE'
        assert assets.add_reference(version, reference)['items']
        assert len(calls) == (3 if change == 'code' else 2)
    else:
        assert state['availability'] == 'CORRUPT'
        assert state['integrity'] == state['readability'] == 'FAILED'


@pytest.mark.parametrize(('name', 'contents', 'expected'), [
    ('episodes/episode-one.npz', b'corrupt', 'CORRUPT'),
    ('episodes/episode-one.npz', None, 'MISSING'),
    ('episodes/episode-one.json', b'null', 'CORRUPT'),
    ('manifest.json', b'{}', 'CORRUPT'),
])
def test_remote_inspector_records_byte_failures_and_rechecks_repaired_files(cloud_dataset, name, contents, expected):
    generation, assets, bridge, manifest, calls, _ = cloud_dataset
    path = generation.dataset_directory(manifest['id']) / name
    original = path.read_bytes()
    def damage():
        if contents is None:
            path.unlink()
        else:
            path.write_bytes(contents)
    damage()
    with pytest.raises(HTTPException) as refused:
        bridge.ensure_published(manifest)
    assert refused.value.status_code == 409
    assert assets.list_assets()['total'] == 0
    path.write_bytes(original)
    version = bridge.ensure_published(manifest)['version_id']
    damage()
    app = FastAPI()
    mount_data_assets_api(app, assets)
    with TestClient(app) as client:
        endpoint = f'/api/data-asset-versions/{version}/check-managed'
        response = client.post(endpoint)
        assert response.status_code == 200
        report = response.json()
        assert report['availability'] == expected
        assert report['integrity'] == report['readability'] == 'FAILED'
        reference = {'owner_kind': 'EXTERNAL_CONSUMER', 'owner_id': 'training'}
        with pytest.raises(HTTPException) as blocked:
            assets.add_reference(version, reference)
        assert blocked.value.status_code == 409
        assert assets.version(version)['availability'] == expected
        assert assets.version(version)['last_integrity_check']['remote_inspection'] == report['remote_inspection']
        assert len(calls) == 3
        path.write_bytes(original)
        assert client.post(endpoint).json()['integrity'] == 'PASSED'
        assert assets.add_reference(version, reference)['items']
        with assets._read() as db:
            assert db.execute('SELECT count(*) FROM managed_checks WHERE version_id=?', (version,)).fetchone()[0] == 3


def test_rejected_child_pin_keeps_only_the_failed_parent_observation(cloud_dataset, monkeypatch):
    _, assets, bridge, manifest, _, _ = cloud_dataset
    linked = bridge.ensure_published(manifest)
    parent = linked['version_id']
    child = assets.derive(linked['asset_id'], {'parent_version_ids': [parent], 'process_kind': 'CONVERSION'})
    monkeypatch.setattr(dataset_inspection, 'code_identity', lambda: 'b' * 64)
    with pytest.raises(HTTPException, match='重新核验'), assets._admission_transaction() as db:
        db.execute('INSERT INTO external_references VALUES (?,?,?)', (child['id'], 'GENERATION_BATCH', 'batch'))
        assets.require_available(db, child['id'])
    assert not assets.references(child['id'])['items']
    assert assets.version(parent)['availability'] == 'UNKNOWN'
    assert assets.version(child['id'])['availability'] == 'REGISTERED'


def test_remote_inspection_is_rejected_inside_metadata_transaction(cloud_dataset):
    _, assets, bridge, manifest, calls, _ = cloud_dataset
    with assets.repository.transaction():
        with pytest.raises(RuntimeError, match='metadata transaction'):
            bridge._remote_inspect(manifest['id'], manifest['sha256'])
    assert not calls


def test_transient_read_error_preserves_the_last_managed_check(cloud_dataset, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable

    _, assets, bridge, manifest, calls, _ = cloud_dataset
    version = bridge.ensure_published(manifest)['version_id']
    previous = assets.version(version)

    def unavailable(*_):
        raise VersionReadUnavailable('Object store temporarily unavailable')

    with monkeypatch.context() as patch:
        patch.setattr(bridge, '_sealed_inspection', unavailable)
        with pytest.raises(VersionReadUnavailable), assets.repository.transaction() as db:
            assets.require_available(db, version)
    assert assets.version(version) == previous
    with assets.repository.transaction() as db:
        assets.require_available(db, version)
    assert len(calls) == 1


@pytest.mark.parametrize(('error', 'status'), [
    (QueueFull(), 429), (AdmissionPaused(), 503), (UploadTooLarge(), 413),
    (HTTPException(429, 'queue full'), 429), (HTTPException(503, 'paused'), 503),
    (None, 503), (RuntimeError('pool stopping'), 503), (TimeoutError(), 503),
], ids=['full', 'paused', 'over-budget', 'http-full', 'http-paused', 'cancel', 'stopping', 'timeout'])
def test_interrupted_managed_recheck_keeps_receipt_and_history(cloud_dataset, monkeypatch, error, status):
    generation, assets, bridge, manifest, _, runner = cloud_dataset
    version = bridge.ensure_published(manifest)['version_id']
    previous = assets.version(version)
    app = FastAPI()
    mount_data_assets_api(app, assets)
    path = f'/api/data-asset-versions/{version}/check-managed'
    with TestClient(app) as client:
        with monkeypatch.context() as patch:
            if error is None:
                cancelled = Event()
                cancelled.set()
                patch.setattr(generation, 'stop', cancelled)
            else:
                patch.setattr(runner.executor, 'submit', Mock(side_effect=error))
            response = client.post(path)
            assert response.status_code == status
            if status != 413:
                assert 'Retry-After' in response.headers
        assert not bridge.active_checks
        assert assets.version(version) == previous
        with assets._read() as db:
            assert db.execute('SELECT count(*) FROM managed_checks WHERE version_id=?', (version,)).fetchone()[0] == 1
        result = client.post(path)
        assert result.status_code == 200 and result.json()['integrity'] == 'PASSED'
        assert assets.version(version)['remote_inspection'] != previous['remote_inspection']


def test_import_inspection_reuses_only_the_fenced_sealed_report(services, remote, monkeypatch):  # noqa: F811
    from hashlib import sha256
    from local_platform.cluster_execution.runner import RemoteHandle
    from tests.cluster_execution.sealed_result import sealed_probe_result

    generation, assets, bridge = services
    manifest = published(generation, imported=True)
    runner, store = remote
    profile = ClusterProfile('import-cpu', 'image@sha256:' + 'e' * 64,
                             ('dataset.inspect', 'dataset.import_inspected'), Resources(1, 512, 0, 1024))
    cluster = SimpleNamespace(executor=runner.executor, profile_for=lambda handler, route: profile)
    monkeypatch.setattr(generation.manager, 'cluster_execution', cluster, raising=False)
    identity = dataset_inspection.code_identity()
    inspection = dataset_inspection.run(dict(directory=generation.datasets / manifest['id'], dataset_id=manifest['id'],
                                            manifest_sha256=manifest['sha256'], implementation_sha256=identity))
    report = {'ok': True, 'result': inspection}
    attempt = dict(scope='dataset_import', run_id='import-1', attempt_id='attempt-1', fencing_token=1,
                   pod_uid='pod-1', state='succeeded', cleanup_complete=True, cancelled_at=None,
                   envelope={'handler': 'dataset.import_inspected', 'profile_id': profile.id, 'profile_sha256': profile.sha256,
                             'image_digest': profile.image, 'requirements': profile.resources.to_dict(),
                             'payload': {'invocation': {'request': {'operation': 'import_inspected', 'import_id': 'import-1',
                                                                   'inspection_sha256': identity}}}})
    value = {'manifest': manifest, 'inspection_sha256': sha256(canonical(report)).hexdigest()}
    attempt['result'] = sealed_probe_result(runner.configuration, attempt, worker_value=value,
                                            output_files={'data/inspection.json': report})
    attempt['result_sha256'] = digest(attempt['result'])
    store.rows.append(attempt)
    with runner.verify(RemoteHandle(runner, attempt), attempt) as verified:
        receipt = bridge.import_inspection_receipt(verified, manifest)
        artifact = verified.path('data/inspection.json')
    binding = bridge.ensure_published(manifest, receipt=receipt)
    with assets.repository.transaction() as db:
        assets.require_available(db, binding['version_id'])
    assert len(store.rows) == 1
    attempt['envelope']['payload']['invocation']['request']['import_id'] = 'different-import'
    with pytest.raises(HTTPException, match='409'):
        bridge.ensure_published(manifest, receipt=receipt)
    attempt['envelope']['payload']['invocation']['request']['import_id'] = 'import-1'
    artifact.write_bytes(b'{}')
    with pytest.raises(HTTPException, match='409'):
        bridge.ensure_published(manifest, receipt=receipt)
    assert len(store.rows) == 1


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
