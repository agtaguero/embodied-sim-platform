"""Exercise controller crashes on both sides of a real PickCube dataset promotion."""
import hashlib
import queue
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_json, source_fingerprint, write_episode
from local_platform.generation import capture, pickcube_publication
from local_platform.generation_control.service import GenerationService
from local_platform.native.content import digest, file_digest


class ControllerStopped(BaseException):
    """Simulate abrupt process loss without running a normal exception handler."""


def stop_controller(*args, **kwargs):
    raise ControllerStopped


@pytest.fixture
def session(tmp_path):
    manager = SimpleNamespace(directory=tmp_path, compute_lock=Mock(spec=['assert_owner']), terminate=Mock())
    generation = GenerationService(manager, lambda: [])
    generation.dataset_assets = Mock()
    generation.dataset_assets.ensure_published.return_value = {'id': 'asset-demo'}
    recipe = {'id': 'test.pickcube.capture', 'task_id': 'PickCube-v1', 'capture_backend': 'maniskill',
              'available': True, 'identity_sha256': 'fixture-recipe', 'execution': {'fixture': True}}
    code = capture.code_identity(recipe)
    request = {'recipe_id': recipe['id'], 'split': 'TRAIN', 'device': 'keyboard_mouse', 'seed': 42,
               'max_bytes': 1024**2, 'max_wall_seconds': 60}
    service = capture.CaptureService(manager, generation, catalog=lambda: {'items': [recipe]})
    capture_id, token = 'cap-' + 'a' * 32, 'operator-token'
    directory = service.root / capture_id
    spec = {'id': capture_id, 'recipe': recipe, 'request': request, 'capture_code_sha256': code}
    quality = {'accepted': True, 'native_success': True, 'steps': 1}
    metadata = {'task_id': recipe['task_id'], 'split': request['split'], 'profile': {'action_shape': [4]},
                'quality': quality, 'provenance': {'capture_id': capture_id, 'seed': 42, 'reset_count': 1,
                    'recipe_identity_sha256': recipe['identity_sha256'], 'device': 'keyboard_mouse',
                    'capture_code_sha256': code, 'task_expert_executed': False}}
    arrays = {'obs__rgb_camera': np.ones((2, 2, 2, 3), np.uint8),
              'command__action': np.zeros((1, 4), np.float32), 'rewards': np.ones(1, np.float32),
              'terminated': np.array([True]), 'truncated': np.array([False]), 'sim_time_ns': np.arange(2),
              'state__is_obj_placed': np.array([False, True]), 'state__is_robot_static': np.array([True, True]),
              'state__success': np.array([False, True])}
    path = write_episode(directory / 'output', 'capture-episode', arrays, metadata)
    summary = {'id': capture_id, 'status': 'running', 'steps': 0, 'request': request, 'capture_code_sha256': code,
               'token_sha256': hashlib.sha256(token.encode()).hexdigest()}
    atomic_json(directory / 'spec.json', spec)
    atomic_json(directory / 'session.json', summary)
    record = {'summary': summary, 'directory': directory, 'owned': True, 'spec': spec, 'process': Mock(),
              'execution_lease': Mock(spec=['assert_current', 'release']), 'last_contact': time.monotonic(), 'started': time.monotonic(),
              'responses': queue.Queue()}
    record['responses'].put({'ok': True, 'episode_path': path, 'quality': quality,
                             'recording_sha256': source_fingerprint(metadata, arrays),
                             'episode_sha256': read_json(directory / 'output' / path)['sha256']})
    service.sessions[capture_id] = record
    def restart():
        restarted = capture.CaptureService(manager, generation)
        restarted._recover()
        return restarted.get(capture_id, token)
    return SimpleNamespace(service=service, manager=manager, generation=generation, record=record,
        directory=directory, summary=directory / 'session.json', journal=directory / pickcube_publication.RECEIPT_FILE,
        dataset=generation.datasets / ('dataset-' + capture_id), quality=quality, restart=restart,
        finish=lambda: service.command(capture_id, token, 'finish'))


def crash_after_rename(session, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(session.service, '_publication_committed', stop_controller)
        with pytest.raises(ControllerStopped):
            session.finish()
    assert session.dataset.is_dir() and session.journal.is_file()
    assert 'quality' not in read_json(session.summary)


def test_candidate_and_private_receipt_before_rename_do_not_save(session, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(capture, 'publish_dataset', stop_controller)
        with pytest.raises(ControllerStopped):
            session.finish()
    assert session.journal.is_file() and (session.directory / 'output/episodes/capture-episode.json').is_file()
    assert not session.dataset.exists()
    assert session.restart()['status'] == 'interrupted'
    session.generation.dataset_assets.ensure_published.assert_not_called()


@pytest.mark.parametrize('crash_at', ['renamed', 'saved_before_asset', 'registered_before_saved', 'no_crash'])
def test_reconcile_promoted_capture_and_register_its_asset_once(session, monkeypatch, crash_at):
    with monkeypatch.context() as patch:
        if crash_at == 'renamed':
            patch.setattr(session.service, '_publication_committed', stop_controller)
        elif crash_at == 'saved_before_asset':
            def watchdog_wins(manifest):
                session.service._end(session.record, 'expired', 'device_disconnected')
                assert read_json(session.summary)['status'] == 'saved'
                session.generation.dataset_assets.ensure_published.assert_not_called()
                stop_controller()
            patch.setattr(session.generation, '_link_dataset', watchdog_wins)
        elif crash_at == 'registered_before_saved':
            patch.setattr(session.service, '_end', stop_controller)
        if crash_at == 'no_crash':
            assert session.finish()['status'] == 'saved'
            assert not session.journal.exists()
        else:
            with pytest.raises(ControllerStopped):
                session.finish()
            assert session.journal.is_file()
    status = session.restart()
    assert status['status'] == 'saved' and status['dataset_id'] == session.dataset.name
    assert status['quality'] == session.quality and 'worker' not in status
    assert not session.journal.exists()
    monkeypatch.setattr(pickcube_publication, 'file_digest', lambda *_: pytest.fail('scanned a completed recording'))
    assert session.restart()['status'] == 'saved'
    session.generation.dataset_assets.ensure_published.assert_called_once()


def test_asset_registration_failure_keeps_a_pending_retry(session, monkeypatch):
    crash_after_rename(session, monkeypatch)
    register = session.generation.dataset_assets.ensure_published
    register.side_effect = [ValueError('asset store unavailable'), {'id': 'asset-demo'}]
    assert session.restart()['status'] == 'saved'
    assert session.journal.is_file()
    assert session.restart()['status'] == 'saved'
    assert not session.journal.exists() and register.call_count == 2


@pytest.mark.parametrize('fault', ['seed', 'session_id', 'recipe_identity', 'capture_code', 'worker_success',
                                   'recording_sha', 'manifest_array', 'blob', 'reindexed_blob'])
def test_mutated_promotion_is_never_registered(session, monkeypatch, fault):
    crash_after_rename(session, monkeypatch)
    if fault in ('seed', 'session_id', 'recipe_identity', 'capture_code'):
        path = session.directory / 'spec.json'
        spec = read_json(path)
        if fault == 'seed':
            spec['request']['seed'] += 1
        elif fault == 'session_id':
            spec['id'] += '-other'
        elif fault == 'recipe_identity':
            spec['recipe']['identity_sha256'] = 'other'
        else:
            spec['capture_code_sha256'] = 'different'
        atomic_json(path, spec)
    elif fault in ('worker_success', 'recording_sha'):
        receipt = read_json(session.journal)
        if fault == 'worker_success':
            receipt['worker']['quality']['native_success'] = False
        else:
            receipt['worker']['recording_sha256'] = 'different'
        atomic_json(session.journal, receipt)
    elif fault == 'manifest_array':
        atomic_json(session.dataset / 'manifest.json', [])
    else:
        blob = session.dataset / 'episodes/capture-episode.npz'
        with blob.open('rb+') as stream:
            stream.write(b'x')
        if fault == 'reindexed_blob':
            index_file = blob.with_suffix('.json')
            index = read_json(index_file)
            del index['sha256']
            index['array_sha256'] = file_digest(blob)
            index['sha256'] = digest(index)
            atomic_json(index_file, index)
            manifest_file = session.dataset / 'manifest.json'
            manifest = read_json(manifest_file)
            del manifest['sha256']
            manifest['episodes'][0]['sha256'] = index['sha256']
            manifest['sha256'] = digest(manifest)
            atomic_json(manifest_file, manifest)
    summary = session.restart()
    assert summary['status'] == 'failed' and summary['reason'] == 'publication_recovery_failed'
    assert 'quality' not in summary and 'dataset_id' not in summary
    session.generation.dataset_assets.ensure_published.assert_not_called()


@pytest.mark.parametrize('status', ['cancelled', 'rejected', 'failed', 'expired'])
def test_terminal_failure_never_adopts_a_dataset(session, monkeypatch, status):
    crash_after_rename(session, monkeypatch)
    atomic_json(session.summary, dict(read_json(session.summary), status=status))
    monkeypatch.setattr(pickcube_publication, 'file_digest', lambda *_: pytest.fail('opened a failed capture'))
    summary = session.restart()
    assert summary['status'] == status and 'quality' not in summary
    session.generation.dataset_assets.ensure_published.assert_not_called()


def test_legacy_capture_without_a_receipt_is_readable_but_never_adopted(session, monkeypatch):
    crash_after_rename(session, monkeypatch)
    session.journal.unlink()
    assert session.restart()['status'] == 'interrupted'
    metadata, arrays = next(iter_episodes(session.dataset))
    assert metadata['T'] == 1 and arrays['state__success'][-1]
    session.generation.dataset_assets.ensure_published.assert_not_called()


def test_remote_promotion_requires_acknowledged_capture_cleanup_before_repair(session, monkeypatch):
    crash_after_rename(session, monkeypatch)
    atomic_json(session.summary, dict(read_json(session.summary), cluster_attempt_id='attempt-1'))
    with pytest.raises(RuntimeError, match='原集群配置'):
        session.restart()
    executor = Mock()
    session.manager.cluster_execution = SimpleNamespace(executor=executor)
    executor.wait.return_value = {'cleanup_complete': False}
    with pytest.raises(RuntimeError, match='尚未确认退出'):
        session.restart()
    assert session.journal.is_file() and read_json(session.summary)['status'] == 'running'
    session.generation.dataset_assets.ensure_published.assert_not_called()
    executor.wait.return_value = {'cleanup_complete': True}
    assert session.restart()['status'] == 'saved'
    executor.cancel.assert_called_with('attempt-1')
    executor.wait.assert_called_with('attempt-1', timeout=30)
