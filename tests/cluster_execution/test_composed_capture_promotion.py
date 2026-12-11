"""A worker-sealed episode is promoted once under its capture and Pod fences."""
from contextlib import nullcontext
import shutil
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from local_platform.composed_capture.promotion import recovered_demonstration
from local_platform.composed_capture.publication import EPISODE_PATH
from local_platform.composed_capture.service import ComposedCaptureService, WORKER
from local_platform.data_assets.dataset import publish_dataset, read_manifest, source_fingerprint, write_episode
from local_platform.generation_control.service import GenerationService
from local_platform.native.worker_identity import worker_code_identity


@pytest.fixture
def sealed(tmp_path):
    instance = {'content_sha256': 'a' * 64}
    source = {'instance': instance}
    family = 'source-' + instance['content_sha256']
    quality = {'accepted': True, 'native_success': True, 'steps': 1}
    capture_id, task_id = 'cap-' + 'b' * 32, 'task-fixture'
    code = worker_code_identity(WORKER)
    arrays = {'obs__rgb_overview': np.ones((2, 2, 3, 3), np.uint8),
              'command__actuator_controls': np.ones((1, 7)), 'rewards': np.ones(1),
              'terminated': np.array([True]), 'truncated': np.array([False]), 'sim_time_ns': np.arange(2, dtype=np.int64)}
    metadata = {'task_id': task_id, 'source_family_id': family, 'profile': {'capture_schema': 'composed-capture.v1'},
                'provenance': {'source': source}, 'quality': quality, 'split': 'TRAIN'}
    fingerprint = source_fingerprint(metadata, arrays)
    pod = tmp_path / 'pod' / 'capture'
    assert write_episode(pod, 'capture-episode', arrays, metadata) == EPISODE_PATH
    manifest = publish_dataset(pod, pod / 'sealed', {
        'id': 'dataset-' + capture_id, 'capture_id': capture_id, 'task_id': task_id, 'created_at': 'fixture',
        'capture_code_sha256': code, 'source': source, 'split': 'TRAIN', 'recording_sha256': fingerprint,
        'device': 'keyboard_mouse', 'status': 'READY', 'native_success_verified': True,
        'quality_origin': 'native_teleoperation'}, [EPISODE_PATH])
    cluster = Mock()
    profile = cluster.profile_for.return_value
    profile.image, profile.sha256 = 'worker@sha256:' + 'e' * 64, 'f' * 64
    verified = Mock(spec=['handle', 'assert_current', 'copy_tree'])
    verified.handle.attempt = {'envelope': {'image_digest': profile.image, 'profile_sha256': profile.sha256}}
    verified.handle.executor.store.lock = threading.RLock()
    verified.copy_tree.side_effect = lambda prefix, target: shutil.copytree(tmp_path / 'pod' / prefix, target)
    manager = SimpleNamespace(directory=tmp_path / 'platform', cluster_execution=cluster)
    generation = GenerationService(manager, lambda: {})
    service = ComposedCaptureService(manager, generation, composed_tasks=Mock())
    directory = service.root / capture_id
    (directory / 'output' / 'files').mkdir(parents=True)
    record = {'summary': {'id': capture_id, 'mode': 'keyboard_control', 'source': source,
                          'request': {'instance': instance}, 'capture_code_sha256': code},
              'directory': directory, 'owned': True, 'execution_lease': Mock(spec=['assert_current']), 'remote_capture': Mock(),
              'manifest_sha256': manifest['sha256'], 'recording_sha256': fingerprint, 'finish_quality': quality}
    service._fetch_remote_output(record, verified)
    return service, record, verified, manifest


def test_fenced_publication_recovers_after_promotion_before_terminal_session_write(sealed):
    service, record, verified, manifest = sealed
    assert service._publish(record, EPISODE_PATH) == manifest
    assert record['ending'] == ('saved', 'operator_finished', False)
    verified.assert_current.assert_called()
    assert service.generation.list_datasets()['items'] == [manifest]
    assert service.generation._family_aliases()[manifest['recording_sha256']] == manifest['episodes'][0]['source_family_id']
    summary = record['summary'].copy()
    del summary['dataset_id'], summary['quality']
    recovered = recovered_demonstration(service.generation, summary)
    assert recovered['dataset_id'] == manifest['id'] and recovered['status'] == 'saved'
    assert recovered['quality'] == record['summary']['quality']


@pytest.mark.parametrize('damaged', ['manifest.json', EPISODE_PATH])
def test_restart_marks_only_the_capture_with_an_unreadable_promotion_failed(sealed, damaged):
    from local_platform.data_assets.dataset import atomic_json, read_json

    service, record, _, manifest = sealed
    pending = dict(record['summary'], status='running')
    service._publish(record, EPISODE_PATH)
    path = record['directory'] / 'session.json'
    atomic_json(path, pending)
    atomic_json(service.generation.datasets / manifest['id'] / damaged, None)
    service.manager.compute_lock = Mock(spec=['assert_owner'])
    service.composed_tasks.repo.transaction.return_value = nullcontext()
    service._recover()
    failed = read_json(path)
    assert failed['status'] == 'failed' and failed['reason'] == 'publication_recovery_failed'
    assert 'dataset_id' not in failed and 'quality' not in failed
    assert service._recovered


@pytest.mark.parametrize('fault', ['cancelled', 'stale_profile', 'worker_receipt', 'damaged_bytes', 'lost_fence'])
def test_refused_promotion_never_exposes_dataset(sealed, fault):
    service, record, verified, manifest = sealed
    if fault == 'cancelled':
        record['ending'] = ('cancelled', 'operator_cancelled', False)
    if fault == 'stale_profile':
        service.manager.cluster_execution.profile_for.return_value.sha256 = 'changed'
    if fault == 'worker_receipt':
        record['recording_sha256'] = '0' * 64
    if fault == 'damaged_bytes':
        sealed_path = record['directory'] / 'output' / 'sealed' / manifest['id']
        index = read_manifest(sealed_path)['episodes'][0]['path']
        (sealed_path / index).with_suffix('.npz').write_bytes(b'corrupt')
    if fault == 'lost_fence':
        verified.assert_current.side_effect = [None, RuntimeError('cancelled during transfer')]
    with pytest.raises((ValueError, RuntimeError)):
        service._publish(record, EPISODE_PATH)
    assert service.generation.list_datasets()['items'] == []
    assert service.generation._families() == service.generation._family_aliases() == {}
    assert 'quality' not in record['summary']
    assert recovered_demonstration(service.generation, record['summary']) is None
