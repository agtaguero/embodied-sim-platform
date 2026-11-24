"""Real HTTP/process/gRPC protocol tests; synthetic adapter is explicitly test-only."""
import copy
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid

import numpy as np
import pytest

from local_platform.external_policy import ExternalControlClient, ExternalControlError, ExternalCleanupPending, ExternalSessions
from local_platform.external_policy.host import ControlHTTPServer, SessionHost
from local_platform.external_policy.protocol import digest, read_private, session_request, write_private
from local_platform.integration import resolve_binding
from local_platform.integration.external_bindings import validate_descriptor, descriptor_digest, LIBERO_REFERENCE_POINT
from local_platform.models.policy_client import PolicyClientV2

ROOT = Path(__file__).resolve().parents[2]
AUTH_ENV = 'EXTERNAL_POLICY_TEST_TOKEN'


class ExplicitProtocolAdapter:
    model_kind = 'external_policy_v2'
    io_profile = 'robot-observation-v1'
    output_profile = 'robot-action-v1'
    action_dim = 7
    observation_specs = None

    def __init__(self, config, request):
        if config.get('environment_report'):
            Path(config['environment_report']).write_text(json.dumps(dict(os.environ)))
        if config.get('helper_pid_file'):
            helper_code = """import os,signal,sys,time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(60)
"""
            subprocess.Popen([sys.executable, '-c', helper_code, config['helper_pid_file']],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=dict(os.environ), start_new_session=config.get('helper_new_session', False))
            until(lambda: Path(config['helper_pid_file']).exists())
            if config.get('exit_after_helper'):
                os._exit(17)
        time.sleep(config.get('load_delay', 0))
        if config.get('fail'):
            raise ValueError('deliberate test adapter failure')
        version = request['model_version']
        desc = version['descriptor']
        self.manifest = {'id': version['id'], 'descriptor': desc, 'release_id': desc['release_id']}
        self.manifest_sha256 = version['content_sha256']
        self.weights_sha256 = desc['weights_sha256']
        self.prediction_horizon, self.execution_horizon = desc['prediction_horizon'], desc['execution_horizon']
        self.calls = 0

    def reset(self, seed):
        self.calls = 0

    def validation_report(self):
        return {'test_only': True, 'synthetic_protocol_fixture': True}

    def predict_chunk(self, observation, instruction):
        self.calls += 1
        return [{'schema_version': 'robot-action.v1', 'sample_period_s': .05,
                 'groups': [{'name': 'arm', 'kind': 'ee_delta_pose', 'values': [self.calls / 100., 0, 0, 0, 0, 0],
                             'units': 'm,rad', 'frame': 'world', 'reference': 'measured', 'reference_point': LIBERO_REFERENCE_POINT},
                            {'name': 'gripper', 'kind': 'gripper_direction', 'values': [0],
                             'units': 'direction', 'positive': 'close'}]} for _ in range(self.prediction_horizon)]


def create_test_adapter(config, request):
    return ExplicitProtocolAdapter(config, request)


def descriptor():
    return validate_descriptor({'algorithm': 'explicit-protocol-fixture', 'release_id': 'test-only-v1',
        'weights_sha256': 'a' * 64, 'input_profile': 'robot-observation-v1', 'output_profile': 'robot-action-v1',
        'prediction_horizon': 2, 'execution_horizon': 2, 'targets': ['libero-panda-osc-v1']})


def config_for(endpoint):
    desc = descriptor()
    version = {'id': 'version-test', 'content_sha256': descriptor_digest(desc), 'descriptor': desc}
    model = {**version, 'status': 'READY', 'model_kind': 'external_policy_v2', 'algorithm': desc['algorithm']}
    plan = resolve_binding(model, {'benchmark_id': 'libero', 'id': 'test-task', 'suite': 'libero_10'})
    return {'external_service': {'endpoint': endpoint, 'auth_env': AUTH_ENV}, 'model_version': version,
        'scope': {'project_id': 'test', 'run_id': 'run', 'attempt_id': 'attempt', 'shard_id': 'shard', 'policy_epoch': uuid.uuid4().hex},
        'binding': {'model_id': version['id'], 'model_manifest_sha256': version['content_sha256'],
                    'policy_runtime_release_id': 'external-policy-v2', 'policy_adapter_release_id': desc['release_id'],
                    'io_profile_id': desc['input_profile'], 'execution_profile_id': 'test-execution'},
        'integration_plan': plan, 'startup_timeout_seconds': 8, 'lease_seconds': 2}


def host_config(directory, **adapter_config):
    return {'descriptor': descriptor(), 'auth_env': AUTH_ENV, 'state_directory': str(directory),
            'worker_python': sys.executable, 'working_directory': str(ROOT),
            'adapter_factory': 'tests.models.test_external_policy_sessions:create_test_adapter', 'adapter_config': adapter_config}


@pytest.fixture
def serve(tmp_path, monkeypatch):
    monkeypatch.setenv(AUTH_ENV, 'private-external-control-test-token')
    monkeypatch.setenv('PYTHONPATH', str(ROOT))
    opened = []

    def start(pass_env=None, **adapter_config):
        folder = tmp_path / ('host-' + uuid.uuid4().hex)
        config = host_config(folder, **adapter_config)
        if pass_env is not None:
            config['pass_env'] = pass_env
        host = SessionHost(config)
        server = ControlHTTPServer(('127.0.0.1', 0), host)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opened.append((host, server, thread))
        endpoint = f'http://127.0.0.1:{server.server_port}'
        return host, ExternalControlClient(endpoint, AUTH_ENV), config_for(endpoint)

    yield start
    for host, server, thread in opened:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        host.close()
        assert not host.processes


def until(test, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = test()
        if result:
            return result
        time.sleep(.025)
    raise AssertionError('bounded condition timed out')


def observation():
    return {'schema_version': 'robot-observation.v1',
            'images': {'front': {'data': np.zeros((8, 8, 3), np.uint8), 'role': 'front', 'orientation': 'libero_raw'}},
            'state': {'arm': {'kind': 'ee_pose', 'values': [0, 0, .5, 0, 0, 0, 1],
                              'frame': 'world', 'reference_point': LIBERO_REFERENCE_POINT, 'units': 'm,xyzw'},
                      'gripper': {'kind': 'gripper_opening', 'values': [.1], 'units': 'fraction'}},
            'frames': {'world_from_robot_base': np.eye(4).tolist()}, 'instruction': 'move a block',
            'provenance': {'benchmark': 'libero', 'robot': 'Panda', 'controlled_arm': 'right'}}


def test_real_http_worker_v2_replay_and_service_survives_session_close(serve, tmp_path):
    host, control, config = serve()
    assert control.describe_model() == descriptor()
    sessions = ExternalSessions(tmp_path / 'platform')
    with sessions.session(config) as ready:
        identifier = ready['session_id']
        assert ready['validation']['test_only'] is True
        assert len(host.processes) == 1
        policy = PolicyClientV2(ready['endpoint'], ready['scope'], ready['binding'], ready['token'], ready['integration_plan'])
        try:
            assert policy.describe().protocol_version == '2.0.0'
            context = policy.open_episode('env', 'episode', 42)
            first = policy.act_observation(context, 'env', 'episode', 1, observation(), instruction='move a block', task_id='test-task')
            duplicate = policy.act_observation(context, 'env', 'episode', 1, observation(), instruction='move a block', task_id='test-task')
            second = policy.act_observation(context, 'env', 'episode', 2, observation(), instruction='move a block', task_id='test-task')
            assert first.action == duplicate.action
            assert first.chunk_id == second.chunk_id and second.chunk_offset == 1
            policy.close_episode(context, 'env', 'episode')
        finally:
            policy.close()
        journal = sessions._path(identifier).read_text()
        assert ready['token'] not in journal and os.environ[AUTH_ENV] not in journal
    assert control.query(identifier)['state'] == 'CLOSED'
    assert not host.processes
    assert control.describe_model() == descriptor()
    with sessions.session(config) as other:
        assert other['session_id'] != identifier
    sessions.close()


def test_idempotent_put_conflict_and_closed_never_reopens(serve):
    host, control, config = serve(load_delay=.3)
    identifier = uuid.uuid4().hex
    request = session_request(config)
    initial = control.create(identifier, request)
    assert control.create(identifier, request)['request_sha256'] == initial['request_sha256']
    changed = copy.deepcopy(request)
    changed['scope']['policy_epoch'] = 'changed'
    with pytest.raises(ExternalControlError) as conflict:
        control.create(identifier, changed)
    assert conflict.value.status == 409
    assert control.close(identifier)['state'] == 'CLOSED'
    assert control.close(identifier)['state'] == 'CLOSED'
    assert control.create(identifier, request)['state'] == 'CLOSED'
    assert not host.processes
    unknown = uuid.uuid4().hex
    assert control.close(unknown)['state'] == 'CLOSED'
    assert control.create(unknown, request)['state'] == 'CLOSED'


def test_timeout_after_create_queries_before_retry(serve, tmp_path, monkeypatch):
    host, control, config = serve()
    calls = []
    original_create, original_query = host.create, host.query

    def slow_create(identifier, payload):
        calls.append('create')
        response = original_create(identifier, payload)
        time.sleep(.15)
        return response

    def query(identifier):
        calls.append('query')
        return original_query(identifier)

    monkeypatch.setattr(host, 'create', slow_create)
    monkeypatch.setattr(host, 'query', query)
    original_client_create = ExternalControlClient.create

    def short_create_deadline(client, identifier, request):
        previous = client.timeout
        client.timeout = .05
        try:
            return original_client_create(client, identifier, request)
        finally:
            client.timeout = previous

    monkeypatch.setattr(ExternalControlClient, 'create', short_create_deadline)
    with ExternalSessions(tmp_path / 'platform').session(config) as ready:
        assert ready['protocol_version'] == '2.0.0'
    assert calls[:2] == ['create', 'query'] and calls.count('create') == 1


def test_loading_and_execution_renew_prevents_expiry(serve, tmp_path):
    host, control, config = serve(load_delay=1.5)
    config['lease_seconds'] = 1
    with ExternalSessions(tmp_path / 'platform').session(config) as ready:
        time.sleep(1.1)
        assert control.query(ready['session_id'])['state'] == 'READY'
    assert not host.processes


def test_unrenewed_loading_session_expires_and_releases_only_child(serve):
    host, control, config = serve(load_delay=2)
    config['lease_seconds'] = 1
    identifier = uuid.uuid4().hex
    control.create(identifier, session_request(config))
    until(lambda: control.query(identifier)['state'] == 'EXPIRED')
    assert not host.processes
    assert control.renew(identifier)['state'] == 'EXPIRED'
    assert control.describe_model() == descriptor()


def test_cancel_during_loading_closes_worker(serve, tmp_path):
    host, control, config = serve(load_delay=2)
    cancelled = threading.Event()
    timer = threading.Timer(.25, cancelled.set)
    timer.start()
    sessions = ExternalSessions(tmp_path / 'platform')
    try:
        with pytest.raises(InterruptedError):
            with sessions.session(config, cancel=cancelled.is_set):
                pytest.fail('cancelled load cannot become ready')
    finally:
        timer.join()
    assert not host.processes
    assert all(row['state'] == 'CLOSED' for row in host.records.values())


def test_invalid_ready_identity_closes_and_does_not_leak_token(serve, tmp_path, monkeypatch):
    host, _, config = serve()
    original = host.query

    def changed(identifier):
        response = original(identifier)
        if response['state'] == 'READY':
            response['scope']['policy_epoch'] = 'wrong'
        return response

    monkeypatch.setattr(host, 'query', changed)
    sessions = ExternalSessions(tmp_path / 'platform')
    with pytest.raises(RuntimeError, match='frozen request'):
        with sessions.session(config):
            pytest.fail('invalid identity cannot yield')
    assert not host.processes
    assert next(iter(host.records.values()))['state'] == 'CLOSED'


def test_recover_closes_orphans_but_skips_another_live_owner(serve, tmp_path):
    host, control, config = serve()
    directory = tmp_path / 'platform'
    sessions = ExternalSessions(directory)
    other = ExternalSessions(directory)
    with sessions.session(config) as ready:
        assert other.recover() == {'closed': 0, 'pending': 0}
        assert control.query(ready['session_id'])['state'] == 'READY'
    identifier = uuid.uuid4().hex
    request = session_request(config)
    orphan = {'id': identifier, 'state': 'CREATING', 'request': request, 'external_service': config['external_service']}
    sessions._save(orphan)
    control.create(identifier, request)
    assert other.recover() == {'closed': 1, 'pending': 0}
    assert control.query(identifier)['state'] == 'CLOSED' and not host.processes


def test_unreachable_cleanup_stays_durable_until_recovery(serve, tmp_path, monkeypatch):
    host, control, config = serve()
    sessions = ExternalSessions(tmp_path / 'platform')
    original = ExternalControlClient.close
    with pytest.raises(ExternalCleanupPending) as error:
        with sessions.session(config) as ready:
            monkeypatch.setattr(ExternalControlClient, 'close', lambda *_: (_ for _ in ()).throw(TimeoutError()))
    record = read_private(sessions._path(ready['session_id']))
    assert record['state'] == 'CLOSING'
    assert error.value.session_ids == (ready['session_id'],)
    assert not sessions.cleanup_confirmed(ready['session_id'])
    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config):
            pytest.fail('unconfirmed cleanup must prevent new allocation')
    assert len(host.records) == 1
    monkeypatch.setattr(ExternalControlClient, 'close', original)
    assert sessions.recover() == {'closed': 1, 'pending': 0}
    assert sessions.cleanup_confirmed(ready['session_id'])
    assert not host.processes


def test_auth_loopback_no_redirect_or_proxy(serve, monkeypatch):
    host, control, config = serve()
    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:1')
    assert control.describe_model() == descriptor()
    monkeypatch.setenv(AUTH_ENV, 'wrong-but-long-enough-token')
    bad = ExternalControlClient(config['external_service']['endpoint'], AUTH_ENV)
    with pytest.raises(ExternalControlError) as error:
        bad.describe_model()
    assert error.value.status == 401
    for endpoint in ('http://example.com:80', 'http://127.0.0.1:80@evil.test:80', 'https://127.0.0.1:80', 'http://127.0.0.1:80?secret=1'):
        with pytest.raises(ValueError):
            ExternalControlClient(endpoint, AUTH_ENV)


def test_model_mismatch_worker_failure_and_state_directory_ownership(serve, tmp_path):
    host, control, config = serve(fail=True)
    request = session_request(config)
    request['model_version']['descriptor']['weights_sha256'] = 'b' * 64
    with pytest.raises(ExternalControlError) as error:
        control.create(uuid.uuid4().hex, request)
    assert error.value.status == 400
    with pytest.raises(RuntimeError, match='already owned'):
        SessionHost(host.config)
    with pytest.raises(RuntimeError, match='FAILED'):
        with ExternalSessions(tmp_path / 'platform').session(config):
            pytest.fail('failed worker cannot yield')
    assert not host.processes


def process_running(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().split()[2] != 'Z'
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_reaped_child_disappears_between_proc_open_and_read(monkeypatch):
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"],
                          stdin=subprocess.PIPE) as child:
        path = Path(f"/proc/{child.pid}/stat")

        def read_after_exit(target):
            assert target == path
            with target.open() as status:
                child.communicate(input=b"x", timeout=5)
                return status.read()

        monkeypatch.setattr(Path, "read_text", read_after_exit)
        assert not process_running(child.pid)


def test_crashed_host_kills_child_and_restart_never_adopts_stale_epoch(tmp_path, monkeypatch):
    monkeypatch.setenv(AUTH_ENV, 'private-external-control-test-token')
    monkeypatch.setenv('PYTHONPATH', str(ROOT))
    config_path, ready_path = tmp_path / 'host.json', tmp_path / 'ready.json'
    config = host_config(tmp_path / 'state')
    write_private(config_path, config)
    processes = []

    def start():
        ready_path.unlink(missing_ok=True)
        process = subprocess.Popen([sys.executable, '-m', 'local_platform.external_policy.host',
            '--config', str(config_path), '--ready-file', str(ready_path)], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(process)
        until(ready_path.exists)
        return process, read_private(ready_path)

    try:
        process, ready = start()
        control = ExternalControlClient(ready['endpoint'], AUTH_ENV)
        request = session_request(config_for(ready['endpoint']))
        identifier = uuid.uuid4().hex
        control.create(identifier, request)
        until(lambda: control.query(identifier)['state'] == 'READY')
        journal = read_private(tmp_path / 'state' / ('session-' + identifier + '.json'))
        worker_pid = journal['ready']['pid']
        assert process_running(worker_pid)
        process.kill()
        process.wait(timeout=3)
        until(lambda: not process_running(worker_pid))
        restarted, after = start()
        assert after['host_epoch'] != ready['host_epoch']
        second = ExternalControlClient(after['endpoint'], AUTH_ENV)
        assert second.query(identifier)['state'] == 'FAILED'
        assert second.create(identifier, request)['state'] == 'FAILED'
        assert second.close(identifier)['state'] == 'FAILED'
        assert second.describe_model() == descriptor()
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_unknown_create_queries_not_found_before_exact_retry(serve, tmp_path, monkeypatch):
    host, _, config = serve()
    calls = []
    original_create, original_query = ExternalControlClient.create, ExternalControlClient.query

    def create(client, identifier, request):
        calls.append(('create', identifier, digest(request)))
        if len(calls) == 1:
            raise TimeoutError('request never arrived')
        return original_create(client, identifier, request)

    def query(client, identifier):
        calls.append(('query', identifier))
        return original_query(client, identifier)

    monkeypatch.setattr(ExternalControlClient, 'create', create)
    monkeypatch.setattr(ExternalControlClient, 'query', query)
    with ExternalSessions(tmp_path / 'platform').session(config):
        pass
    assert [row[0] for row in calls[:3]] == ['create', 'query', 'create']
    assert calls[0] == calls[2]
    assert not host.processes


def test_cancel_during_execution_closes_lease_without_stopping_service(serve, tmp_path):
    host, control, config = serve()
    config['lease_seconds'] = 1
    cancelled = threading.Event()
    with pytest.raises(RuntimeError, match='lease was lost'):
        with ExternalSessions(tmp_path / 'platform').session(config, cancel=cancelled.is_set) as ready:
            cancelled.set()
            until(lambda: control.query(ready['session_id'])['state'] == 'CLOSED')
    assert not host.processes
    assert control.describe_model() == descriptor()


def test_http_redirect_is_rejected_without_following_location(serve, monkeypatch):
    from local_platform.external_policy.host import ControlHandler
    _, control, _ = serve()
    paths = []

    def redirect(handler, status, value):
        paths.append(handler.path)
        handler.send_response(302)
        handler.send_header('Location', '/redirect-target')
        handler.send_header('Content-Length', '0')
        handler.end_headers()
        handler.close_connection = True

    monkeypatch.setattr(ControlHandler, '_reply', redirect)
    with pytest.raises(ExternalControlError) as error:
        control.describe_model()
    assert error.value.status == 302 and paths == ['/v1/model']


def test_startup_deadline_closes_loading_worker(serve, tmp_path):
    host, control, config = serve(load_delay=3)
    config['startup_timeout_seconds'] = 1
    with pytest.raises((TimeoutError, RuntimeError), match='timed out|FAILED'):
        with ExternalSessions(tmp_path / 'platform').session(config):
            pytest.fail('startup budget must terminate the worker')
    assert not host.processes
    assert control.describe_model() == descriptor()


def test_host_startup_deadline_during_status_read_preserves_cause_and_cleanup(serve, tmp_path, monkeypatch):
    host, control, config = serve(load_delay=3)
    config.update(startup_timeout_seconds=1, lease_seconds=10, control_timeout_seconds=5)
    sessions = ExternalSessions(tmp_path / 'platform')
    timeout_seen = threading.Event()
    status_read = threading.Event()
    confirmed, query = host._cleanup_confirmed, host.query
    observed = []

    def hold_receipt(record):
        if record.get('error') == 'startup_timeout' and not status_read.is_set():
            timeout_seen.set()
            return False
        return confirmed(record)

    def read_during_shutdown(identifier):
        # Let the host's real startup deadline expire while this HTTP GET is in flight.
        assert timeout_seen.wait(4)
        with host.lock:
            view = query(identifier)
            observed.append((view, host.processes[identifier]))
        status_read.set()
        return view

    with monkeypatch.context() as patch:
        patch.setattr(host, '_cleanup_confirmed', hold_receipt)
        patch.setattr(host, 'query', read_during_shutdown)
        try:
            with pytest.raises(RuntimeError, match='loading timed out'):
                with sessions.session(config):
                    pytest.fail('a closing worker cannot start a policy session')
        finally:
            status_read.set()
    (view, process), = observed
    assert (view['state'], view['closing'], view['error']) == ('STARTING', True, 'startup_timeout')
    assert 'token' not in view and 'endpoint' not in view
    assert process.poll() is not None and not host.processes
    assert sessions.cleanup_confirmed(view['id'])
    assert control.query(view['id'])['state'] == 'FAILED'


def test_delete_applied_but_http_reply_lost_requires_confirmed_recovery(serve, tmp_path, monkeypatch):
    from local_platform.external_policy.host import ControlHandler
    host, control, config = serve()
    sessions = ExternalSessions(tmp_path / 'platform')
    original = ControlHandler._reply

    def lose_delete_reply(handler, status, value):
        if handler.command == 'DELETE':
            handler.close_connection = True
            handler.connection.close()
            return
        return original(handler, status, value)

    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config) as ready:
            monkeypatch.setattr(ControlHandler, '_reply', lose_delete_reply)
    assert control.query(ready['session_id'])['state'] == 'CLOSED'
    assert not host.processes
    assert not sessions.cleanup_confirmed(ready['session_id'])
    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config):
            pytest.fail('a lost close receipt must block allocation')
    assert len(host.records) == 1
    monkeypatch.setattr(ControlHandler, '_reply', original)
    assert sessions.recover() == {'closed': 1, 'pending': 0}
    with sessions.session(config):
        pass
    assert len(host.records) == 2


def test_unreachable_http_control_preserves_cleanup_ownership(serve, tmp_path, monkeypatch):
    host, control, config = serve()
    sessions = ExternalSessions(tmp_path / 'platform')
    original_client = sessions._client

    def unreachable(record):
        # A real refused loopback HTTP connection, not a mocked close result.
        import socket
        reservation = socket.socket()
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
        reservation.close()
        return ExternalControlClient(f'http://127.0.0.1:{port}', AUTH_ENV, .05)

    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config) as ready:
            monkeypatch.setattr(sessions, '_client', unreachable)
    assert not sessions.cleanup_confirmed(ready['session_id'])
    assert len(sessions.pending()) == 1
    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config):
            pytest.fail('unreachable cleanup must block allocation')
    monkeypatch.setattr(sessions, '_client', original_client)
    assert sessions.recover() == {'closed': 1, 'pending': 0}
    assert not host.processes


def test_unresponsive_supervisor_never_becomes_a_terminal_receipt(serve, tmp_path):
    host, control, config = serve()
    sessions = ExternalSessions(tmp_path / 'platform')

    try:
        with pytest.raises(ExternalCleanupPending):
            with sessions.session(config) as ready:
                identifier = ready['session_id']
                child = host.processes[identifier]
                os.kill(child.pid, signal.SIGSTOP)
        assert child.poll() is None
        response = control.query(identifier)
        assert response['state'] == 'STARTING' and response['closing'] is True
        assert 'token' not in response
        assert not sessions.cleanup_confirmed(identifier)
        with pytest.raises(ExternalCleanupPending):
            with sessions.session(config):
                pytest.fail('failed child stop must block fresh allocations')
        assert child.poll() is None and len(host.records) == 1
    finally:
        os.kill(child.pid, signal.SIGCONT)
        assert sessions.recover() == {'closed': 1, 'pending': 0}
    assert child.poll() is not None
    assert control.query(identifier)['state'] == 'CLOSED'


def test_journal_write_failure_still_stops_child_without_confirming_release(serve, tmp_path, monkeypatch):
    host, control, config = serve()
    sessions = ExternalSessions(tmp_path / 'platform')
    original_save = host._save

    def storage_failed(record):
        raise OSError('injected journal write failure')

    with pytest.raises(ExternalCleanupPending):
        with sessions.session(config) as ready:
            identifier = ready['session_id']
            child = host.processes[identifier]
            monkeypatch.setattr(host, '_save', storage_failed)
    assert child.poll() is not None
    assert not sessions.cleanup_confirmed(identifier)
    assert control.query(identifier).get('closing') is True
    monkeypatch.setattr(host, '_save', original_save)
    assert sessions.recover() == {'closed': 1, 'pending': 0}
    assert control.query(identifier)['state'] == 'CLOSED'


def test_terminal_state_seen_by_renewal_is_reported_instead_of_a_lost_lease(tmp_path, monkeypatch):
    # Renewal can observe FAILED before the loading poll does; the cause is the
    # terminal session state, not a lost lease.
    monkeypatch.setenv(AUTH_ENV, 'private-external-control-test-token')
    config = config_for('http://127.0.0.1:9')
    config['lease_seconds'] = 1

    class Control:
        timeout = 1

        def __init__(self, record):
            self.record = record

        def state(self, identifier, value):
            request = self.record['request']
            return {'id': identifier, 'request_sha256': digest(request), 'model_version': request['model_version'],
                    'scope': request['scope'], 'binding': request['binding'],
                    'integration_plan_sha256': request['integration_plan']['sha256'],
                    'budgets': request['budgets'], 'state': value}

        def create(self, identifier, _request):
            return self.state(identifier, 'STARTING')

        def query(self, identifier):
            return self.state(identifier, 'STARTING')

        def renew(self, identifier):
            return self.state(identifier, 'FAILED')

        def close(self, identifier):
            return self.state(identifier, 'CLOSED')
    monkeypatch.setattr(ExternalSessions, '_client', lambda self, record: Control(record))
    with pytest.raises(RuntimeError, match='became FAILED'):
        with ExternalSessions(tmp_path / 'platform').session(config):
            pytest.fail('a failed session cannot yield')


def test_workers_receive_the_allowlist_plus_declared_variables_only(serve, tmp_path, monkeypatch):
    monkeypatch.setenv('HF_TOKEN', 'declared-hub-token')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'undeclared-secret')
    monkeypatch.setenv('SIM_PLATFORM_AUTH_TOKEN', 'platform-access-token')
    monkeypatch.setenv('UNRELATED_SETTING', 'not-allowlisted')
    report = tmp_path / 'worker-environment.json'
    host, control, config = serve(pass_env=['HF_TOKEN'], environment_report=str(report))
    sessions = ExternalSessions(tmp_path / 'platform')
    with sessions.session(config):
        environment = json.loads(report.read_text())
    sessions.close()
    assert environment['HF_TOKEN'] == 'declared-hub-token'
    assert environment['PATH'] == os.environ['PATH']
    for name in ('AWS_SECRET_ACCESS_KEY', 'SIM_PLATFORM_AUTH_TOKEN', 'UNRELATED_SETTING', AUTH_ENV):
        assert name not in environment


def test_worker_accepts_a_declared_environment_variable_named_base(serve, tmp_path, monkeypatch):
    monkeypatch.setenv('base', 'adapter-specific-base-value')
    report = tmp_path / 'worker-environment.json'
    host, _, config = serve(pass_env=['base'], environment_report=str(report))
    sessions = ExternalSessions(tmp_path / 'platform')
    with sessions.session(config):
        assert json.loads(report.read_text())['base'] == 'adapter-specific-base-value'
    sessions.close()
    assert not host.processes


@pytest.mark.parametrize('pass_env,message', [
    (['MISSING_ADAPTER_SETTING'], 'not set: MISSING_ADAPTER_SETTING'),
    ([AUTH_ENV], 'other than auth_env'), (['HF_TOKEN', 'HF_TOKEN'], 'distinct'), ('HF_TOKEN', 'distinct'),
    (['bad-name'], 'distinct')])
def test_host_rejects_invalid_or_unset_pass_env_at_start(tmp_path, monkeypatch, pass_env, message):
    monkeypatch.setenv(AUTH_ENV, 'private-external-control-test-token')
    monkeypatch.setenv('HF_TOKEN', 'declared-hub-token')
    monkeypatch.delenv('MISSING_ADAPTER_SETTING', raising=False)
    with pytest.raises(ValueError, match=message):
        SessionHost({**host_config(tmp_path / 'host'), 'pass_env': pass_env})


@pytest.fixture
def helper_reaper():
    """Reap only this test's helper zombies, including assertion-failure cleanup."""
    from local_platform.native.processes import process_identity
    libc, previous, identities = ctypes.CDLL(None, use_errno=True), ctypes.c_int(), []
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0

    def track(pid):
        try:
            identities.append(process_identity(pid))
        except FileNotFoundError:
            pass  # A successful supervisor may already have reaped this helper.
        return pid

    yield track
    try:
        for identity in identities:
            try:
                if process_identity(identity['pid']) == identity:
                    os.kill(identity['pid'], signal.SIGKILL)
                    os.waitpid(identity['pid'], 0)
            except (FileNotFoundError, ProcessLookupError, ChildProcessError):
                pass
    finally:
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize('ending', ['delete', 'host_close', 'expiry', 'startup_failure', 'leader_exit'])
@pytest.mark.parametrize('separate_session', [False, True])
def test_session_terminal_receipt_requires_helper_tree_exit(helper_reaper, serve, tmp_path, ending, separate_session):
    marker = tmp_path / 'helper.pid'
    host, control, config = serve(helper_pid_file=str(marker), helper_new_session=separate_session,
        fail=ending == 'startup_failure', exit_after_helper=ending == 'leader_exit')
    config['lease_seconds'] = 1 if ending == 'expiry' else 8
    identifier = uuid.uuid4().hex
    control.create(identifier, session_request(config))
    until(marker.exists)
    helper = helper_reaper(int(marker.read_text()))
    if ending in {'delete', 'host_close'}:
        until(lambda: control.query(identifier)['state'] == 'READY')
        assert process_running(helper)
        if ending == 'delete':
            assert control.close(identifier)['state'] == 'CLOSED'
        else:
            host.close()
            assert host.query(identifier)['state'] == 'CLOSED'
    else:
        state = 'EXPIRED' if ending == 'expiry' else 'FAILED'
        until(lambda: control.query(identifier)['state'] == state)
    assert not process_running(helper)
    assert not host.processes


def test_close_keeps_state_ownership_until_terminal_journal_write_can_retry(serve, monkeypatch):
    host, control, config = serve()
    identifier = uuid.uuid4().hex
    control.create(identifier, session_request(config))
    until(lambda: control.query(identifier)['state'] == 'READY')
    saved = host._save

    def failed_write(record):
        raise OSError('injected journal write failure')

    monkeypatch.setattr(host, '_save', failed_write)
    with pytest.raises(RuntimeError, match='cleanup has not been confirmed'):
        host.close()
    assert not host.guard.closed and not host.processes
    assert host.query(identifier)['closing'] is True
    with pytest.raises(RuntimeError, match='already owned'):
        SessionHost(host.config)
    monkeypatch.setattr(host, '_save', saved)
    host.close()
    assert host.guard.closed and host.query(identifier)['state'] == 'CLOSED'


def test_reaped_worker_pid_is_never_used_to_signal_a_process_group(monkeypatch):
    from local_platform.native import process_tree as worker_processes
    process = subprocess.Popen([sys.executable, '-c', 'pass'], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=dict(os.environ))
    process.wait(timeout=3)
    signals = []
    monkeypatch.setattr(worker_processes.os, 'killpg', lambda *args: signals.append(args))
    with pytest.raises(RuntimeError, match='reaped before'):
        worker_processes.WorkerTree(process).close()
    assert not signals


def test_pending_cleanup_retries_failed_journal_write_once(serve, monkeypatch):
    host, control, config = serve(load_delay=30)
    config['lease_seconds'] = 15
    identifier = uuid.uuid4().hex
    control.create(identifier, session_request(config))
    supervisor = until(lambda: host.processes.get(identifier))
    os.kill(supervisor.pid, signal.SIGSTOP)
    try:
        with host.lock:
            save = host._save
            writes = []

            def persist(record):
                if record.get('terminal_intent'):
                    writes.append(record['terminal_intent'])
                    if len(writes) == 1:
                        raise OSError('temporary journal write failure')
                save(record)

            monkeypatch.setattr(host, '_save', persist)
            assert not host._terminal(identifier, 'CLOSED')
            assert 'terminal_intent' not in read_private(host._path(identifier))
            for _ in range(4):
                assert not host._terminal(identifier, 'CLOSED')
            assert read_private(host._path(identifier))['terminal_intent'] == 'CLOSED'
            assert writes == ['CLOSED', 'CLOSED']
            for _ in range(2):
                assert not host._terminal(identifier, 'FAILED', 'worker_failed')
            intent = read_private(host._path(identifier))
            assert intent['terminal_intent'] == 'CLOSED' and intent['error'] == 'worker_failed'
            assert writes == ['CLOSED', 'CLOSED', 'CLOSED']
    finally:
        os.kill(supervisor.pid, signal.SIGCONT)
    until(lambda: control.query(identifier)['state'] == 'CLOSED')
    assert identifier not in host.processes


def test_slow_cleanup_of_one_session_does_not_block_other_sessions(serve):
    host, control, config = serve(load_delay=30)
    # The paused supervisor deliberately exceeds a cleanup request budget.
    # Keep the unrelated session alive until its explicit close is tested.
    config['lease_seconds'] = 15
    slow, other = uuid.uuid4().hex, uuid.uuid4().hex
    for identifier in (slow, other):
        control.create(identifier, session_request(config))
    supervisor = until(lambda: host.processes.get(slow))
    until(lambda: other in host.processes)
    os.kill(supervisor.pid, signal.SIGSTOP)
    outcome = {}

    def close_slow():
        try:
            control.close(slow)
        except ExternalControlError as exc:
            outcome['status'] = exc.status

    closer = threading.Thread(target=close_slow)
    try:
        closer.start()
        time.sleep(.2)
        started = time.monotonic()
        assert control.renew(other)['state'] == 'STARTING'
        assert time.monotonic() - started < .5
        closer.join(timeout=5)
        assert outcome == {'status': 503}
    finally:
        os.kill(supervisor.pid, signal.SIGCONT)
        closer.join(timeout=5)

    def closed(identifier):
        try:
            return control.close(identifier)['state'] == 'CLOSED'
        except ExternalControlError:
            return False
    until(lambda: closed(slow))
    until(lambda: closed(other))


def test_supervisor_that_fails_before_starting_a_worker_releases_its_session(serve, monkeypatch):
    from local_platform.external_policy import host as host_module
    original = host_module.write_private

    def unreadable_supervisor_config(path, value):
        if Path(path).name.endswith('.config.json'):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write('{not json')
            return
        original(path, value)

    monkeypatch.setattr(host_module, 'write_private', unreadable_supervisor_config)
    host, control, config = serve()
    identifier = uuid.uuid4().hex
    control.create(identifier, session_request(config))
    until(lambda: control.query(identifier)['state'] == 'FAILED')
    assert identifier not in host.processes
    assert control.close(identifier)['state'] == 'FAILED'
