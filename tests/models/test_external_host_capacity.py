"""Real CPU host crashes must not turn live helpers into released capacity."""
from contextlib import suppress
import os
from pathlib import Path
import signal
import subprocess
import sys
import uuid

import pytest

from local_platform.execution_capacity import ExecutionCapacity
from local_platform.external_policy import ExternalCleanupPending, ExternalControlClient, ExternalControlError, ExternalSessions
from local_platform.external_policy.protocol import TERMINAL, digest, read_private, session_request, write_private
from local_platform.model_entry.cleanup import ExternalCleanup
from tests.models.test_external_policy_sessions import (
    AUTH_ENV, ROOT, config_for, host_config, process_running, until,
)
from tests.models.test_external_policy_sessions import helper_reaper as helper_reaper

class HostProcess:
    """Restart the real HTTP service on the same endpoint and private journal."""
    def __init__(self, directory, monkeypatch, **adapter):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True)
        (directory / 'state').mkdir(mode=0o700)
        self.config_path, self.ready_path = directory / 'host.json', directory / 'ready.json'
        self.config = host_config(directory / 'state', **adapter)
        self.process = None
        monkeypatch.setenv(AUTH_ENV, 'private-capacity-crash-fixture-token')

    def start(self):
        self.ready_path.unlink(missing_ok=True)
        write_private(self.config_path, self.config)
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'local_platform.external_policy.host', '--config', str(self.config_path),
             '--ready-file', str(self.ready_path)], cwd=ROOT,
            env={**os.environ, 'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        until(self.ready_path.exists)
        ready = read_private(self.ready_path)
        self.config['port'] = int(ready['endpoint'].rsplit(':', 1)[1])
        # Let DELETE return its explicit pending response after the host's
        # bounded cleanup wait, rather than testing an earlier socket timeout.
        self.control = ExternalControlClient(ready['endpoint'], AUTH_ENV, timeout_seconds=3)
        return config_for(ready['endpoint'])

    def crash(self):
        self.process.kill()
        self.process.wait(timeout=5)

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


def process_state(pid):
    raw = Path(f'/proc/{pid}/stat').read_text()
    return raw[raw.rfind(')') + 2:].split()


def assert_reserved(capacity, sessions, identifier):
    assert not sessions.cleanup_confirmed(identifier)
    assert capacity.snapshot()['active_count'] == 1
    assert capacity.claim('test', 'must-not-overlap-' + uuid.uuid4().hex, timeout=0) is None


@pytest.mark.parametrize('state', sorted(TERMINAL))
def test_closing_terminal_response_cannot_release_a_held_capacity_lease(tmp_path, monkeypatch, state):
    sessions = ExternalSessions(tmp_path / 'platform')
    identifier = 'closing-terminal-receipt'
    write_private(sessions._path(identifier), {'id': identifier, 'state': 'CLOSING',
        'external_service': {'endpoint': 'http://127.0.0.1:8100', 'auth_env': AUTH_ENV}})
    class Provider:
        closing = True

        def close(self, identifier):
            return {'id': identifier, 'state': state, 'closing': self.closing}
    provider = Provider()
    monkeypatch.setattr(sessions, '_client', lambda _: provider)
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    cleanup = ExternalCleanup(sessions, capacity)
    cleanup.hold(capacity.claim('external_model_validation', 'held', mode='cpu_shared'), [identifier])
    try:
        cleanup._reconcile()
        assert_reserved(capacity, sessions, identifier)
        provider.closing = False
        cleanup._reconcile()
        assert sessions.cleanup_confirmed(identifier)
        assert capacity.snapshot()['active_count'] == 0
        cleanup._reconcile()  # Repeated receipts cannot release another attempt.
    finally:
        provider.closing = False
        cleanup.close()
        capacity.close()


@pytest.mark.parametrize('platform_restart', [False, True])
def test_crashed_host_retains_capacity_until_supervisor_reclaims_helper(
        tmp_path, monkeypatch, request, platform_restart):
    reap_helper = request.getfixturevalue('helper_reaper')
    marker = tmp_path / 'helper.pid'
    host = HostProcess(tmp_path / 'provider', monkeypatch, helper_pid_file=str(marker))
    platform = tmp_path / 'platform'
    sessions = ExternalSessions(platform)
    capacity = ExecutionCapacity(platform / 'capacity', cpu_slots=1).start()
    cleanup = ExternalCleanup(sessions, capacity)
    lease = capacity.claim('external_model_validation', 'real-crash', mode='cpu_shared')
    context, supervisor, suspended, identifier = None, None, False, None
    try:
        config = host.start()
        config.update(lease_seconds=30, control_timeout_seconds=3)
        context = sessions.session(config)
        ready = context.__enter__()
        identifier = ready['session_id']
        journal = read_private(host.directory / 'state' / ('session-' + identifier + '.json'))
        worker = journal['ready']['pid']
        supervisor = int(process_state(worker)[1])
        # Reap parents before descendants so assertion-failure cleanup can wait
        # every newly adopted child after the independent supervisor exits.
        reap_helper(supervisor)
        reap_helper(worker)
        helper = reap_helper(int(marker.read_text()))
        assert supervisor != host.process.pid, 'worker must have an independent cleanup owner'
        assert process_running(helper)
        os.kill(supervisor, signal.SIGSTOP)
        suspended = True
        until(lambda: process_state(supervisor)[0] == 'T')
        host.crash()
        host.start()
        assert process_running(helper)
        view = host.control.query(identifier)
        assert view['state'] not in TERMINAL and view['closing'] is True
        replay = host.control.create(identifier, session_request(config))
        assert replay['state'] not in TERMINAL and replay['closing'] is True
        with pytest.raises(ExternalControlError) as refused:
            host.control.close(identifier)
        assert refused.value.status == 503
        with pytest.raises(ExternalCleanupPending) as pending:
            context.__exit__(None, None, None)
        context = None
        cleanup.hold(lease, pending.value.session_ids)
        cleanup._reconcile()
        assert_reserved(capacity, sessions, identifier)

        if platform_restart:
            # End the old in-process owner, then reconstruct from durable data.
            # There is no external helper FD that could otherwise hide this gap.
            with pytest.raises(RuntimeError, match='尚未确认关闭'):
                cleanup.close()
            capacity.close()
            sessions = ExternalSessions(platform)
            capacity = ExecutionCapacity(platform / 'capacity', cpu_slots=1).start()
            cleanup = ExternalCleanup(sessions, capacity)
            cleanup.start()
            assert_reserved(capacity, sessions, identifier)
            active = capacity.snapshot()['active'][0]
            assert active['scope'] == 'external_session_cleanup' and active['mode'] == 'exclusive'

        os.kill(supervisor, signal.SIGCONT)
        suspended = False
        until(lambda: not process_running(helper))
        until(lambda: host.control.query(identifier)['state'] in TERMINAL)
        cleanup._reconcile()
        assert sessions.cleanup_confirmed(identifier)
        assert capacity.snapshot()['active_count'] == 0
        next_lease = capacity.claim('test', 'cleanup-confirmed', timeout=0)
        assert next_lease is not None
        next_lease.release()
    finally:
        if suspended:
            with suppress(ProcessLookupError):
                os.kill(supervisor, signal.SIGCONT)
        if context is not None:
            with suppress(Exception):
                context.__exit__(None, None, None)
        host.close()
        # Failure-path teardown is not evidence of successful cleanup.
        with suppress(RuntimeError, OSError):
            cleanup.close()
        capacity.close()


def test_legacy_restarted_terminal_rebuilds_the_platform_cleanup_fence(tmp_path, monkeypatch):
    host = HostProcess(tmp_path / 'provider', monkeypatch)
    identifier = 'legacy-host-restarted-session'
    legacy_request = session_request(config_for('http://127.0.0.1:8100'))
    write_private(host.directory / 'state' / ('session-' + identifier + '.json'), {
        'id': identifier, 'state': 'FAILED', 'error': 'host_restarted', 'ready': None,
        'request': legacy_request, 'request_sha256': digest(legacy_request), 'host_epoch': 'old-host-epoch',
    })
    sessions = ExternalSessions(tmp_path / 'platform')
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    cleanup = ExternalCleanup(sessions, capacity)
    try:
        config = host.start()
        write_private(sessions._path(identifier), {'id': identifier, 'state': 'CLOSING',
            'external_service': config['external_service'], 'control_timeout_seconds': 3})
        view = host.control.query(identifier)
        assert view['state'] not in TERMINAL and view['closing'] is True
        replay = host.control.create(identifier, legacy_request)
        assert replay['state'] not in TERMINAL and replay['closing'] is True
        cleanup.start()
        assert_reserved(capacity, sessions, identifier)
        assert capacity.snapshot()['active'][0]['scope'] == 'external_session_cleanup'
        cleanup._reconcile()
        assert_reserved(capacity, sessions, identifier)
        with pytest.raises(RuntimeError, match='尚未确认关闭'):
            cleanup.close()
        assert capacity.snapshot()['active_count'] == 1
    finally:
        with suppress(RuntimeError, OSError):
            cleanup.close()
        host.close()
        capacity.close()
