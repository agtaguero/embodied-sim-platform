"""Synthetic candidate arrays verify publication placement, never native qualification."""
import hashlib
import json
import queue
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation import cluster_capture as remote
from local_platform.cluster_pod.capture_publication import run_publication
from local_platform.data_assets.dataset import write_episode, iter_episodes
from local_platform.native.content import canonical
from local_platform.generation import capture as local
from local_platform.generation_control.records import GenerationRecords


def test_capture_freeze_stages_bytes_and_keeps_receipt(tmp_path, monkeypatch):
    profile = SimpleNamespace(image='runtime@sha256:' + 'a' * 64, sha256='b' * 64)
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile)
    handle = SimpleNamespace(attempt_id='attempt', fencing_token=1,
        attempt={'envelope': {'requirements': {'cpu_slots': 1}}, 'bootstrap': {}}, assert_current=lambda: None)
    releases = []
    class Runner:
        def __init__(self, _):
            pass
        @contextmanager
        def run(self, *a, **kw):
            try:
                yield SimpleNamespace(result={'recipe': {'id': a[3]['recipe_id'], 'task_id': 'unit', 'available': True,
                'resource_mode': 'cpu_shared', 'execution': {'python': sys.executable}},
                'capture_code_sha256': 'capture', 'worker_code_sha256': 'worker',
                'cluster': {'image_digest': profile.image, 'profile_sha256': profile.sha256}},
                attempt={'attempt_id': 'freeze', 'result_sha256': 'receipt'},
                handle=SimpleNamespace(cleanup_inputs=lambda: None))
            finally:
                releases.append('freeze')
        def begin(self, *a, **kw):
            assert isinstance(kw['inputs']['capture.json'], bytes)
            assert json.loads(kw['inputs']['capture.json'])['cluster']['preflight_result_sha256'] == 'receipt'
            return handle
    monkeypatch.setattr(remote, 'RemoteWorkerRunner', Runner)
    monkeypatch.setattr(remote.CaptureTransport, 'ready', lambda *a: {'ok': True, 'steps': 0})
    manager = SimpleNamespace(directory=tmp_path, cluster_execution=cluster,
                              compute_lock=SimpleNamespace(assert_owner=lambda: None))
    service = local.CaptureService(manager, None)
    result = service.create({'recipe_id': 'portable.panda_push_cube.mujoco.capture.v1'})
    assert result['status'] == 'running' and releases == ['freeze']


def test_capture_chooses_declared_backend_profile():
    assert remote.capture_route('portable.panda_push_cube.mujoco.capture.v1') == 'capture.portable'
    assert remote.capture_route('maniskill.PushCube-v1.capture.v1') == 'capture.maniskill'
    with pytest.raises(Exception, match='固定的云端录制'):
        remote.capture_route('unknown.capture.v1')


def test_cloud_capture_options_never_scan_controller_runtimes(tmp_path, monkeypatch):
    profile = SimpleNamespace(image='runtime@sha256:' + 'a' * 64, sha256='b' * 64)
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile,
        executor=SimpleNamespace(configuration=SimpleNamespace(profiles={'capture': profile}, routes={})))
    calls = []
    closed = []
    cleaned = []
    class Runner:
        def __init__(self, _):
            pass
        @contextmanager
        def run(self, scope, identifier, handler, invocation, **kwargs):
            calls.append(kwargs['route'])
            try:
                yield SimpleNamespace(result={'items': [{'id': name, 'task_id': 'image-task', 'backend_id': 'image-backend',
                        'available': False, 'reason': 'Target image requires native qualification'} for name in invocation['recipe_ids']],
                        'cluster': {'image_digest': profile.image, 'profile_sha256': profile.sha256}},
                        handle=SimpleNamespace(cleanup_inputs=lambda: cleaned.append(kwargs['route'])))
            finally:
                closed.append(kwargs['route'])
    monkeypatch.setattr(remote, 'RemoteWorkerRunner', Runner)
    service = local.CaptureService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster), None,
        catalog=lambda: pytest.fail('Cloud options scanned host runtime'))
    value = service.options()
    assert calls == cleaned == closed
    assert value['items'] and all(row['task_id'] == 'image-task' for row in value['items'])
    assert 'capture.portable' in calls and 'capture.maniskill' in calls
    before = len(calls)
    assert service.options() == value and len(calls) == before


@pytest.mark.parametrize('refreshing', [True, False])
def test_pending_or_failed_image_check_keeps_capture_disabled(tmp_path, refreshing):
    from local_platform.generation.capture_admission import AdmissionCaptureService

    status = {'task_id': 'catalog-check', 'refreshing': refreshing,
              'error': None if refreshing else 'Image qualification unavailable'}
    profile = SimpleNamespace(sha256='b' * 64)
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile,
        display_probes=SimpleNamespace(observe=lambda *a, **kw: (status, None)),
        executor=SimpleNamespace(configuration=SimpleNamespace(profiles={'capture': profile}, routes={})))
    service = AdmissionCaptureService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster), None)
    try:
        value = service.options()
        assert value['checks'] and all(check['task_id'] == 'catalog-check' for check in value['checks'])
        assert value['items'] and all(not item['available'] and not item['preflight_required'] for item in value['items'])
        assert all(item['validation_status'] == ('pending' if refreshing else 'unavailable') for item in value['items'])
    finally:
        service.close()


def test_capture_publication_validates_arrays_in_worker_private_directory(tmp_path):
    candidate = tmp_path / 'candidate'; candidate.mkdir()
    output = tmp_path / 'worker'; output.mkdir()
    recipe = {'id': 'unit', 'task_id': 'unit', 'capture_backend': 'portable', 'identity_sha256': 'new-image',
              'execution': {'python': '/immutable/runtime/python'}}
    code = local.code_identity(recipe)
    arrays = {'obs__rgb': np.zeros((3, 4, 4, 3), np.uint8), 'obs__qpos': np.zeros((3, 2), np.float32),
              'command__joint_position': np.ones((2, 2), np.float32), 'rewards': np.array([0., 1.]),
              'terminated': np.array([False, True]), 'truncated': np.array([False, False]),
              'sim_time_ns': np.array([0, 10, 20], np.int64)}
    path = write_episode(candidate, 'capture-episode', arrays, {'task_id': 'unit',
        'profile': {'command_fields': {'command__joint_position': {'units': 'rad'}}},
        'provenance': {'capture_code_sha256': code}, 'quality': {'accepted': True, 'native_success': True}})
    identity = {'image_digest': 'publisher@sha256:' + 'a' * 64, 'profile_sha256': 'b' * 64}
    spec = {'schema': 'cluster-capture-spec.v1', 'id': 'cap-test', 'recipe': recipe, 'capture_code_sha256': code,
            'request': {'max_bytes': 1024**2, 'split': 'TRAIN', 'device': 'keyboard_mouse'}}
    document = {'schema': 'cluster-capture-publication.v1', 'cluster': identity, 'spec': spec,
                'episode_path': path, 'families': {}, 'aliases': {},
                'capture_attempt_id': 'capture-attempt', 'capture_artifacts_sha256': 'original-manifest'}
    source = tmp_path / 'publication.json'; source.write_bytes(canonical(document))
    result = run_publication({'document': str(source), 'capture_directory': str(candidate)},
                             SimpleNamespace(output=output, envelope=identity, check=lambda: None))
    assert result['manifest']['capture_id'] == 'cap-test'
    assert result['capture_attempt_id'] == 'capture-attempt'
    assert len(list(iter_episodes(output / result['dataset_prefix']))) == 1
    assert not list(tmp_path.rglob('*.sqlite3'))
    assert json.loads(source.read_bytes()) == document


def test_remote_publish_does_not_decode_arrays_on_controller(tmp_path, monkeypatch):
    service = local.CaptureService(SimpleNamespace(directory=tmp_path), None)
    service._assert_current = lambda _: None
    monkeypatch.setattr(local, 'read_episode', lambda *a, **kw: pytest.fail('Controller decoded episode'))
    monkeypatch.setattr(local, 'write_episode', lambda *a, **kw: pytest.fail('Controller packed arrays'))
    monkeypatch.setattr(remote, 'publish', lambda *a: {'id': 'remote-dataset'})
    assert service._publish({'spec': {}, 'remote_capture': True}, 'episode.json') == {'id': 'remote-dataset'}


def test_long_finish_does_not_block_another_capture_heartbeat(tmp_path):
    manager = SimpleNamespace(directory=tmp_path, compute_lock=SimpleNamespace(assert_owner=lambda: None))
    service = local.CaptureService(manager, None)
    started, release = threading.Event(), threading.Event()
    class Transport:
        def command(self, operation, packet=None):
            if operation == 'finish':
                started.set()
                assert release.wait(3)
                return {'ok': True, 'episode_path': None, 'quality': {'accepted': False}}
            return {'ok': True, 'steps': 7}
    token = 'test-session-token'
    identifiers = ['cap-' + '1' * 32, 'cap-' + '2' * 32]
    for identifier in identifiers:
        directory = service.root / identifier; directory.mkdir()
        service.sessions[identifier] = {'owned': True, 'directory': directory, 'responses': queue.Queue(),
            'execution_lease': SimpleNamespace(assert_current=lambda: None, release=lambda *_: None),
            'remote_capture': Transport(), 'last_contact': time.monotonic(), 'started': time.monotonic(),
            'view': {}, 'summary': {'id': identifier, 'status': 'running', 'request': {'max_wall_seconds': 60},
                                   'token_sha256': hashlib.sha256(token.encode()).hexdigest()}}
    errors = []
    def finish():
        try:
            service.command(identifiers[0], token, 'finish')
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=finish); thread.start()
    try:
        assert started.wait(1)
        assert service.command(identifiers[1], token, 'heartbeat')['steps'] == 7
    finally:
        release.set(); thread.join(3)
    assert not thread.is_alive() and not errors
    assert service.sessions[identifiers[0]]['summary']['status'] == 'rejected'


@pytest.mark.parametrize('decision', ['cancel_before_promotion', 'cancel_after_promotion', 'lost_fence', 'invalid_manifest'])
def test_capture_cancel_and_publication_share_terminal_decision(tmp_path, monkeypatch, decision):
    """Succeeded Pod fences do not replace the controller session's cancel fence."""
    blocked, resume, cancel_started = threading.Event(), threading.Event(), threading.Event()
    identifier, token = 'cap-' + '3' * 32, 'capture-secret'
    profile = SimpleNamespace(image='capture@sha256:' + 'a' * 64, sha256='b' * 64)
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile,
        executor=SimpleNamespace(store=SimpleNamespace(get=lambda _: {
            'state': 'succeeded', 'cleanup_complete': True, 'result_sha256': 'freeze-proof'})))
    linked, outcomes, reservations = [], [], []
    held = []
    @contextmanager
    def ownership(name):
        held.append(name)
        try:
            yield
        finally:
            assert held.pop() == name
    def reserve(value):
        assert held == ['capture', 'publication']
        reservations.append(value)
    root = tmp_path / 'generation'; root.mkdir()
    def link(manifest):
        if decision == 'cancel_after_promotion':
            blocked.set()
            assert resume.wait(3)
        linked.append(manifest['id'])
    generation = SimpleNamespace(root=root, records=GenerationRecords(root), datasets=root / 'datasets', lock=threading.RLock(),
        dataset_assets=SimpleNamespace(reserve_families=reserve), _families=lambda: {}, _family_aliases=lambda: {},
        _merge_families=lambda value: value, _merge_aliases=lambda value: value, _link_dataset=link)
    service = local.CaptureService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster,
        compute_lock=SimpleNamespace(assert_owner=lambda: None)), generation)
    directory = service.root / identifier; directory.mkdir()
    spec = {'id': identifier, 'recipe': {'task_id': 'unit', 'execution': {'python': '/image/python'}},
        'capture_code_sha256': 'code', 'cluster': {'route': 'capture.portable',
            'image_digest': profile.image, 'profile_sha256': profile.sha256,
            'preflight_attempt_id': 'freeze', 'preflight_result_sha256': 'freeze-proof'}}
    manifest = {'id': 'dataset-' + identifier, 'capture_id': identifier, 'task_id': 'unit',
                'capture_code_sha256': 'code', 'execution': spec['recipe']['execution']}
    def original_copy(prefix, destination):
        destination.mkdir()
        (destination / 'candidate.json').write_text('{}')
    released = []
    @contextmanager
    def pinned(name, result):
        try:
            yield result
        finally:
            released.append(name)

    original = SimpleNamespace(assert_current=lambda: None, copy_tree=original_copy,
        handle=SimpleNamespace(ownership_guard=lambda: ownership('capture')),
        attempt={'attempt_id': 'capture-succeeded'}, manifest={'sha256': 'sealed-capture'})
    def publication_copy(prefix, destination):
        if decision != 'cancel_after_promotion':
            blocked.set()
            assert resume.wait(3)
        destination.mkdir()
        (destination / 'dataset.json').write_bytes(canonical(manifest))
    checks = 0
    def check_current():
        nonlocal checks
        checks += 1
        if decision == 'lost_fence' and checks == 2:
            raise RuntimeError('Remote attempt superseded before publication')
    publication = SimpleNamespace(assert_current=check_current, copy_tree=publication_copy,
        handle=SimpleNamespace(ownership_guard=lambda: ownership('publication'),
            executor=SimpleNamespace(store=SimpleNamespace(lock=threading.RLock()))), result={
            'manifest': manifest, 'families': {}, 'aliases': {}, 'dataset_prefix': 'datasets/final',
            'capture_attempt_id': 'capture-succeeded', 'capture_artifacts_sha256': 'sealed-capture'})
    class Runner:
        def __init__(self, _):
            pass
        def run(self, *args, **kwargs):
            return pinned("publication", publication)
    monkeypatch.setattr(remote, 'RemoteWorkerRunner', Runner)
    service.sessions[identifier] = record = {'owned': True, 'directory': directory, 'spec': spec,
        'execution_lease': SimpleNamespace(assert_current=lambda: None, release=outcomes.append),
        'remote_capture': SimpleNamespace(handle=SimpleNamespace(wait=lambda **_: pinned("capture", original)),
            command=lambda *args: {'ok': True, 'episode_path': 'candidate.json', 'quality': {'accepted': True}}),
        'responses': queue.Queue(), 'last_contact': time.monotonic(), 'started': time.monotonic(),
        'view': {}, 'summary': {'id': identifier, 'status': 'running', 'request': {'max_wall_seconds': 60},
            'token_sha256': hashlib.sha256(token.encode()).hexdigest()}}
    finished, cancelled, errors = [], [], []
    destination = generation.datasets / manifest['id']
    if decision == 'invalid_manifest':
        destination.mkdir(parents=True)
        (destination / 'manifest.json').write_text('[]')
    def finish():
        try:
            finished.append(service.command(identifier, token, 'finish'))
        except Exception as exc:
            errors.append(exc)
    def cancel():
        cancel_started.set()
        cancelled.append(service.command(identifier, token, 'cancel'))
    finish_thread = threading.Thread(target=finish); finish_thread.start()
    cancel_thread = None
    try:
        assert blocked.wait(2)
        if decision == 'cancel_before_promotion':
            cancel()
            assert cancelled[0]['status'] == 'cancelled'
            assert 'quality' not in cancelled[0]
        elif decision == 'cancel_after_promotion':
            cancel_thread = threading.Thread(target=cancel); cancel_thread.start()
            assert cancel_started.wait(1)
            cancel_thread.join(.05)
            assert cancel_thread.is_alive(), 'Cancel must wait for the atomic promotion decision'
    finally:
        resume.set()
        finish_thread.join(3)
        if cancel_thread is not None:
            cancel_thread.join(3)
    assert not finish_thread.is_alive() and (cancel_thread is None or not cancel_thread.is_alive())
    assert released == ["capture", "publication", "capture"]
    assert not list(root.glob('.capture-publication-*'))
    if decision != 'cancel_after_promotion':
        status = 'cancelled' if decision == 'cancel_before_promotion' else 'failed'
        assert errors and not finished and record['summary']['status'] == status
        assert 'quality' not in service.get(identifier, token)
        assert 'quality' not in json.loads((directory / 'session.json').read_text())
        if decision == 'invalid_manifest':
            assert 'JSON object' in str(errors[0])
            assert (destination / 'manifest.json').read_text() == '[]'
        else:
            assert not destination.exists()
        assert not (root / 'source-families.json').exists()
        assert not (root / 'source-family-aliases.json').exists()
        assert not linked and not reservations and outcomes == [status]
    else:
        assert not errors and finished[0]['status'] == cancelled[0]['status'] == 'saved'
        assert finished[0]['quality'] == cancelled[0]['quality'] == {'accepted': True}
        assert linked == [manifest['id']] and outcomes == ['completed']
        assert (generation.datasets / manifest['id']).exists()
