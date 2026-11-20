"""Composed initial-state routing and Pod startup contracts without a live cluster."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.cluster_pod import handlers
from local_platform.generation import composed_capture_cluster as controller
from tests.cluster_execution.test_capture_controller import Handle


@pytest.fixture
def staged(tmp_path, monkeypatch):
    package = tmp_path / 'original'
    robot = package / 'robot' / 'v1' / 'model.xml'
    robot.parent.mkdir(parents=True)
    robot.write_bytes(b'<mujoco/>')
    mesh = robot.parent / 'meshes' / 'link.obj'
    mesh.parent.mkdir()
    mesh.write_bytes(b'v 0 0 0')
    profile = SimpleNamespace(image='worker@sha256:' + 'a' * 64, sha256='b' * 64)
    payload = {'instance': {'kind': 'instance', 'resource_id': 'resource', 'version_id': 'v1',
                            'content_sha256': 'c' * 64},
               'composition': {'nodes': [{'entrypoint': 'robot/v1/model.xml'}]},
               'snapshot': {'sha256': 'd' * 64}, 'implementation_sha256': 'e' * 64}
    handle = Handle()
    cluster = SimpleNamespace(profile_for=Mock(return_value=profile))
    runner = Mock()
    runner.begin.return_value = handle
    monkeypatch.setattr(controller, 'RemoteWorkerRunner', Mock(return_value=runner))
    transport, allocation = controller.begin(cluster, 'capture-fixture', payload, package)
    cluster.profile_for.assert_called_once_with('capture', route='capture.composed_initial_state')
    assert transport.handle is handle and allocation.handle is handle
    args, kwargs = runner.begin.call_args
    assert args[:3] == ('capture', 'capture-fixture', 'capture')
    assert kwargs['profile'] is profile and kwargs['route'] == 'capture.composed_initial_state'
    assert args[3] == {'composed_instance': {'$input': 'instance.json'}, 'asset_package': {'$input': 'assets'}}
    inputs = kwargs['inputs']
    frozen = json.loads(inputs['instance.json'])
    assert frozen == {'schema': 'composed-initial-state-session.v1', 'payload': payload,
                      'cluster': {'image_digest': profile.image, 'profile_sha256': profile.sha256}}
    assert {key: value for key, value in inputs.items() if key != 'instance.json'} == {
        'assets/robot/v1/model.xml': robot, 'assets/robot/v1/meshes/link.obj': mesh}

    # Real Pod localization places the manifest-relative files into its input tree.
    # Recreate that tree while keeping execution and network transport mocked.
    pod_inputs = tmp_path / 'pod-inputs'
    for relative, data in inputs.items():
        target = pod_inputs / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data if isinstance(data, bytes) else data.read_bytes())
    invocation = {key: str(pod_inputs / binding['$input']) for key, binding in args[3].items()}
    output = tmp_path / 'output'
    output.mkdir()
    context = SimpleNamespace(output=output, runtime_root=tmp_path / 'runtime',
        envelope={'image_digest': profile.image, 'profile_sha256': profile.sha256,
                  'attempt_id': handle.attempt_id, 'deadline_seconds': 30},
        environment={'SIM_PLATFORM_WORKER_TOKEN': 'synthetic', 'CUDA_VISIBLE_DEVICES': 'allocated'},
        token='synthetic', report=Mock())
    return invocation, payload, context


def test_pod_runs_fixed_worker_with_bound_payload_and_asset_tree(staged, monkeypatch):
    invocation, payload, context = staged
    frame = {'ok': True, 'steps': 0, 'mode': 'initial_state'}
    session = SimpleNamespace(session_id=context.envelope['attempt_id'], initial=frame, terminal=True,
                              failure=None, sequence=0, close=Mock())
    setup = Mock(return_value=session)
    server = Mock(server_port=8234)
    monkeypatch.setattr(handlers, 'CaptureSession', setup)
    monkeypatch.setattr(handlers, 'CaptureHTTPServer', Mock(return_value=server))
    result = handlers.run_capture(invocation, context)
    request_path = context.output / 'capture-request.json'
    assert json.loads(request_path.read_bytes()) == payload
    args, kwargs = setup.call_args
    assert args == ([sys.executable, '-u', '-m', 'local_platform.composed_capture.worker',
                     '--spec', str(request_path), '--package', invocation['asset_package'],
                     '--output-dir', str(context.output / 'capture')],)
    assert kwargs['cwd'] == context.runtime_root and kwargs['session_id'] == session.session_id
    assert 'SIM_PLATFORM_WORKER_TOKEN' not in kwargs['environment']
    assert kwargs['environment']['CUDA_VISIBLE_DEVICES'] == 'allocated'
    context.report.assert_called_once_with({'session': {'id': session.session_id, 'port': 8234,
                                           'path': '/commands', 'sequence': 0, 'initial': frame}})
    assert result['status'] == 'succeeded' and result['cleanup_complete']
    session.close.assert_called_once()
    server.shutdown.assert_called_once()
    server.server_close.assert_called_once()


@pytest.mark.parametrize('mismatch', ['image_digest', 'profile_sha256', 'schema', 'extra_field', 'asset_package'])
def test_pod_rejects_unbound_document_before_startup(staged, monkeypatch, mismatch):
    invocation, _, context = staged
    document = Path(invocation['composed_instance'])
    frozen = json.loads(document.read_bytes())
    if mismatch in {'image_digest', 'profile_sha256'}:
        frozen['cluster'][mismatch] = 'changed'
    elif mismatch == 'schema':
        frozen['schema'] = 'cluster-capture-spec.v1'
    elif mismatch == 'extra_field':
        frozen['worker'] = 'unbound'
    else:
        sibling = document.parent / 'different-assets'
        sibling.mkdir()
        invocation['asset_package'] = str(sibling)
    document.write_text(json.dumps(frozen))
    spawn = Mock(side_effect=AssertionError('invalid input reached worker'))
    monkeypatch.setattr(handlers, 'CaptureSession', spawn)
    with pytest.raises(ValueError):
        handlers.run_capture(invocation, context)
    spawn.assert_not_called()
    assert not (context.output / 'capture-request.json').exists()


@pytest.mark.parametrize('cleanup_path', ['watchdog', 'restart'])
@pytest.mark.parametrize('mode', ['initial_state', 'keyboard_control'])
def test_lost_submit_reply_keeps_instance_pinned_until_reclamation(tmp_path, cleanup_path, mode):
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.cluster_execution.models import ClusterExecutionError
    from local_platform.cluster_execution.store import AttemptStore
    from local_platform.composed_capture.service import ComposedCaptureService
    from local_platform.execution_capacity.resources import Resources
    from local_platform.resources.service import reference
    from tests.resources.test_composed_tasks_api import application, make_scene, make_task, sample

    with application(tmp_path / 'local') as (client, resources, _, tasks):
        scene, _ = make_scene(client, native_robot=True)
        task = make_task(client, scene)
        instance = sample(client, task)['instance']
        profile = ClusterProfile('test-resource', 'worker@sha256:' + 'a' * 64, ('capture',), Resources(1, 512, 0, 1024))
        inputs = tmp_path / 'inputs'
        inputs.mkdir()
        config = SimpleNamespace(profiles={profile.id: profile}, controller_input_root=str(inputs),
                                 controller_output_root=str(tmp_path / 'outputs'))
        store = AttemptStore(tmp_path / 'cluster')
        try:
            captures = []

            def submit(scope, run_id, **kwargs):
                request = dict(profile_id=profile.id, profile_sha256=profile.sha256, image_digest=profile.image,
                               callback_url='https://unused.example', deadline_seconds=300,
                               handler=kwargs['handler'], payload=kwargs['payload'],
                               requirements={'cpu_slots': 1, 'memory_mib': 512, 'gpu_memory_mib': 0,
                                             'ephemeral_storage_mib': 1024})
                receipt = store.create(scope=scope, run_id=run_id, namespace='test', request=request)
                store.submission_started(receipt['attempt_id'])
                captures.append((run_id, receipt['attempt_id']))
                raise ConnectionError('lost submission response')

            # The staged bundle and submission ledger are real. Neither cancellation
            # nor the first wait proves that the remote worker has been reclaimed.
            executor = SimpleNamespace(configuration=config, store=store, submit=submit,
                                       cancel=store.cancel, wait=lambda aid, timeout: store.get(aid))
            manager = SimpleNamespace(directory=tmp_path / 'local', compute_lock=tasks.capacity,
                                      cluster_execution=SimpleNamespace(executor=executor, profile_for=lambda *a, **kw: profile))
            service = ComposedCaptureService(manager, None, composed_tasks=tasks)
            with pytest.raises(ClusterExecutionError, match='reclamation remains unconfirmed'):
                service.create_initial_state({'instance': reference(instance), 'mode': mode})
            capture_id, attempt_id = captures[0]
            record = service.sessions[capture_id]
            path = record['directory'] / 'session.json'
            summary = json.loads(path.read_bytes())
            assert summary['status'] == 'starting' and summary['cluster_submission']
            assert 'cluster_attempt_id' not in summary and store.get(attempt_id)['state'] == 'cancelling'
            assert resources.repository.external_incoming([instance['version_id']])
            bundle = inputs / store.get(attempt_id)['envelope']['payload']['input_subdirectory']
            assert bundle.is_dir() and (record['directory'] / 'output' / 'files').is_dir()

            if cleanup_path == 'restart':
                recovered = ComposedCaptureService(manager, None, composed_tasks=tasks)
                with pytest.raises(ClusterExecutionError, match='reclamation remains unconfirmed'):
                    recovered._recover()
                assert resources.repository.external_incoming([instance['version_id']])
                store.mark_reclaimed(attempt_id)
                recovered._recover()
                assert json.loads(path.read_bytes())['status'] == 'interrupted'
            else:
                store.mark_reclaimed(attempt_id)
                service._end(record, *record['ending'][:2], preserve_output=record['ending'][2])
                assert json.loads(path.read_bytes())['status'] == 'failed'
            assert not resources.repository.external_incoming([instance['version_id']])
            assert not bundle.exists() and not (record['directory'] / 'output').exists()
        finally:
            store.close()


def test_existing_attempt_ledger_adds_index_on_reopen(tmp_path):
    from local_platform.cluster_execution.store import AttemptStore

    store = AttemptStore(tmp_path)
    store.db.execute('DROP INDEX remote_attempt_by_run')
    store.close()
    reopened = AttemptStore(tmp_path)
    try:
        indexes = {row['name'] for row in reopened.db.execute('PRAGMA index_list(remote_attempts)')}
        assert 'remote_attempt_by_run' in indexes
        assert reopened.latest_for_run('capture', 'missing') is None
    finally:
        reopened.close()
