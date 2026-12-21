"""Cloud native acceptance and legacy recovery never decode controller NPZ arrays."""
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.data_assets.dataset_inspection import inspect_dataset
from local_platform.generation import native_validation
from local_platform.generation_control import service as service_module
from tests.generation.test_generation_native_validation import completed, validation  # noqa: F401
from tests.generation.test_generation_service import plan, submit, wait


@pytest.mark.parametrize('accepted', [True, False])
def test_cloud_native_validation_uses_sealed_metadata_and_fences_publication(validation, monkeypatch, accepted):  # noqa: F811 - imported pytest fixture
    service, _, _ = validation
    frozen, job = completed(validation)
    manifest = service.dataset(job['dataset_id'])
    inspection = inspect_dataset(service.dataset_directory(manifest['id']), manifest['id'], manifest['sha256'])
    inspection[2][0]['quality']['native_success'] = accepted
    events = []
    receipt = {'attempt_id': 'verified-inspection'}
    read_lease = service._export_lease

    def validation_lease(dataset_id, *, manifest_only):
        assert dataset_id == manifest["id"] and manifest_only
        return read_lease(dataset_id, manifest_only=manifest_only)

    monkeypatch.setattr(service, "_export_lease", validation_lease)

    def inspect(dataset_id, sha, registration_id):
        assert registration_id is None
        assert (dataset_id, sha) == (manifest['id'], manifest['sha256'])
        events.append('inspect')
        return inspection, receipt
    def sealed(dataset_id, sha, proof):
        assert proof == receipt
        events.append('fence')
        return inspection
    monkeypatch.setattr(service, 'dataset_assets', SimpleNamespace(validation_inspection=inspect, _sealed_inspection=sealed))
    monkeypatch.setattr(service.manager, 'cluster_execution', object(), raising=False)
    monkeypatch.setattr(service, '_verify_plan_identity', lambda value: None)
    monkeypatch.setattr(native_validation, 'iter_episodes', lambda *a, **k: pytest.fail('Cloud validation used local iteration'))
    monkeypatch.setattr('numpy.load', lambda *a, **k: pytest.fail('Cloud validation decoded local NPZ'))
    verification = dict(verified=True, lerobot_version='0.4.4', episodes=1, frames=2, camera_keys=['rgb'],
                        export_code_sha256=frozen['execution']['lerobot_export_code_sha256'])
    exported = dict(id='export-' + '1' * 32, dataset_sha256=manifest['sha256'], verification=verification)
    archive = service.root / 'verified-export.zip'
    archive.write_bytes(b'sealed exported bytes')
    monkeypatch.setattr(service, 'export_training_dataset', lambda *a: events.append('export') or exported)
    monkeypatch.setattr(service, 'training_export', lambda export_id: (archive, exported))
    if accepted:
        result = service.finalize_native_validation(job['id'])
        assert result['status'] == 'passed'
        assert result['export']['verification']['frames'] == 2
        assert events == ['inspect', 'export', 'fence']
    else:
        with pytest.raises(HTTPException, match='未通过原生成功判定'):
            service.finalize_native_validation(job['id'])
        assert events == ['inspect']


def test_cloud_start_preserves_legacy_job_as_interrupted_without_decoding(generation_service_setup, monkeypatch):
    service, client, _ = generation_service_setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    directory = service.dataset_directory(job['dataset_id'])
    before = {path.relative_to(directory): path.read_bytes() for path in directory.rglob('*') if path.is_file()}
    service.close()
    service._update(job['id'], status='running', dataset_id=None, finished_at=None)
    cluster = SimpleNamespace(executor=SimpleNamespace(store=SimpleNamespace(list=lambda: []),
                                                        configuration=SimpleNamespace(dispatch_workers=1)))
    monkeypatch.setattr(service.manager, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr(service.manager.compute_lock, 'cluster_execution', cluster, raising=False)
    monkeypatch.setattr(service_module, 'iter_episodes', lambda *a, **k: pytest.fail('Legacy cloud recovery decoded local arrays'))
    monkeypatch.setattr('numpy.load', lambda *a, **k: pytest.fail('Legacy cloud recovery decoded local NPZ'))
    service.start()
    recovered = service.job(job['id'])
    assert recovered['status'] == 'interrupted'
    assert recovered['stopped_reason'] == 'needs_new_cluster_plan'
    assert recovered['recovery_reason'] == 'no_remote_attempt'
    assert recovered['dataset_id'] is None
    assert {path.relative_to(directory): path.read_bytes() for path in directory.rglob('*') if path.is_file()} == before
