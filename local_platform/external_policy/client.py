"""Authenticated control client and durable platform-owned session leases.

No user service process is launched, signalled, or adopted by this module.
Session credentials stay in memory; the private ledger stores only an auth
reference and the exact request needed to reconcile ambiguous completion.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import http.client
import json
from pathlib import Path
import threading
import time
import uuid

from .protocol import (MAX_JSON_BYTES, TERMINAL, auth_token, canonical, clone, digest,
                       endpoint_parts, private_directory, read_private, session_id,
                       session_request, write_private)


class ExternalControlError(RuntimeError):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(f'External policy control rejected request ({status}: {code})')


class ExternalCleanupPending(RuntimeError):
    """The service has not confirmed release; execution capacity stays owned."""
    def __init__(self, session_ids, external_service=None):
        self.session_ids = tuple(session_ids)
        self.external_service = clone(external_service) if external_service else None
        super().__init__('External session cleanup is pending confirmation: ' + ', '.join(self.session_ids))


class ExternalControlClient:
    def __init__(self, endpoint, auth_env, timeout_seconds=2.):
        self.host, self.port, self.base = endpoint_parts(endpoint)
        self.token = auth_token(auth_env)
        self.timeout = float(timeout_seconds)
        if not .01 <= self.timeout <= 30:
            raise ValueError('External control timeout must be .01..30 seconds')

    def request(self, method, path, payload=None):
        data = None if payload is None else canonical(payload).encode()
        if data is not None and len(data) > MAX_JSON_BYTES:
            raise ValueError('External session request exceeds limit')
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            connection.request(method, self.base + path, body=data,
                headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            body = response.read(MAX_JSON_BYTES + 1)
            if len(body) > MAX_JSON_BYTES:
                raise RuntimeError('External policy control response exceeds limit')
            # Never follow redirects and never echo a provider response/error body.
            if response.status < 200 or response.status >= 300:
                code = 'control_error'
                try:
                    supplied = json.loads(body).get('error')
                    if supplied in {'not_found', 'conflict', 'unauthorized', 'invalid_request', 'capacity', 'closed'}:
                        code = supplied
                except (ValueError, AttributeError):
                    pass
                raise ExternalControlError(response.status, code)
            try:
                value = json.loads(body)
            except ValueError as exc:
                raise RuntimeError('External policy returned invalid JSON') from exc
            if not isinstance(value, dict):
                raise RuntimeError('External policy returned an invalid response')
            return value
        finally:
            connection.close()

    def describe_model(self):
        from local_platform.integration.external_bindings import validate_descriptor
        return validate_descriptor(self.request('GET', '/v1/model'))

    def create(self, identifier, request):
        return self.request('PUT', '/v1/sessions/' + session_id(identifier), request)

    def query(self, identifier):
        return self.request('GET', '/v1/sessions/' + session_id(identifier))

    def renew(self, identifier):
        return self.request('POST', '/v1/sessions/' + session_id(identifier) + '/renew', {})

    def close(self, identifier):
        return self.request('DELETE', '/v1/sessions/' + session_id(identifier))


class ExternalSessions:
    def __init__(self, directory):
        self.directory = private_directory(Path(directory) / 'external-session-owners')
        self.lock = threading.RLock()
        self.active = set()
        self.stopped = threading.Event()

    def _path(self, identifier):
        return self.directory / (session_id(identifier) + '.json')

    def _client(self, record):
        service = record['external_service']
        return ExternalControlClient(service['endpoint'], service['auth_env'], record.get('control_timeout_seconds', 2))

    def _save(self, record):
        with self.lock:
            write_private(self._path(record['id']), record)

    def _close(self, record):
        record['state'] = 'CLOSING'
        self._save(record)
        try:
            response = self._client(record).close(record['id'])
            if (response.get('id') != record['id'] or response.get('state') not in TERMINAL
                    or response.get('closing')):
                raise RuntimeError('External close did not confirm terminal session ownership')
            record['state'] = 'CLOSED'
            self._save(record)
            return True
        except (OSError, ValueError, RuntimeError, http.client.HTTPException):
            # Unknown close outcome is retained for startup reconciliation; bounded
            # server leases also reclaim workers if the user service is unreachable.
            return False

    def recover(self):
        result = {'closed': 0, 'pending': 0}
        for path in sorted(self.directory.glob('*.json')):
            record = read_private(path)
            if record.get('state') == 'CLOSED':
                continue
            with self.lock:
                if record['id'] in self.active:
                    continue
            # Another live platform process may own this ledger entry. flock is
            # released by the kernel on crash and never depends on a reusable PID.
            with (self.directory / (record['id'] + '.lock')).open('a+') as guard:
                try:
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                result['closed' if self._close(record) else 'pending'] += 1
        return result

    def cleanup_confirmed(self, identifier):
        return read_private(self._path(identifier)).get('state') == 'CLOSED'

    def pending(self):
        """Non-secret close receipts that still require reconciliation."""
        result = []
        for path in sorted(self.directory.glob('*.json')):
            record = read_private(path)
            if record.get('state') == 'CLOSING':
                result.append({'id': record['id'], 'state': 'CLOSING',
                               'external_service': record['external_service']})
        return result

    def close(self):
        self.stopped.set()
        with self.lock:
            identifiers = tuple(self.active)
        unresolved = []
        for identifier in identifiers:
            if not self._close(read_private(self._path(identifier))):
                unresolved.append(identifier)
        if unresolved:
            raise ExternalCleanupPending(unresolved)

    @staticmethod
    def _check_response(response, record):
        request = record['request']
        if (response.get('id') != record['id'] or response.get('request_sha256') != digest(request)
                or response.get('model_version') != request['model_version'] or response.get('scope') != request['scope']
                or response.get('binding') != request['binding'] or response.get('integration_plan_sha256') != request['integration_plan']['sha256']
                or response.get('budgets') != request['budgets']):
            raise RuntimeError('External session response differs from the frozen request')
        if response.get('closing'):
            if response.get('state') == 'STARTING' and response.get('error') == 'startup_timeout':
                raise RuntimeError('External policy session loading timed out and is awaiting worker termination')
            raise RuntimeError('External policy session is awaiting worker termination')
        if response.get('state') not in {'STARTING', 'READY', *TERMINAL}:
            raise RuntimeError('External session returned an invalid lifecycle state')
        return response

    @contextmanager
    def session(self, config, cancel=lambda: False):
        user_cancel = cancel
        cancel = lambda: self.stopped.is_set() or user_cancel()
        service = {key: config['external_service'][key] for key in ('endpoint', 'auth_env')}
        self.recover()
        unresolved = [row['id'] for row in self.pending() if row['external_service']['endpoint'] == service['endpoint']]
        if unresolved:
            raise ExternalCleanupPending(unresolved, service)
        request = session_request(config)
        identifier = uuid.uuid4().hex
        record = {'id': identifier, 'state': 'CREATING', 'request': request,
                  'external_service': {key: config['external_service'][key] for key in ('endpoint', 'auth_env')},
                  'control_timeout_seconds': config.get('control_timeout_seconds', 2)}
        client = self._client(record)
        guard_path = self.directory / (identifier + '.lock')
        guard = guard_path.open('a+')
        guard_path.chmod(0o600)
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self._save(record)  # Durable ownership before the first possibly accepted PUT.
        with self.lock:
            self.active.add(identifier)
        stop, lease_lost = threading.Event(), threading.Event()
        # A terminal state seen by renewal is the cause; report it, not the lease.
        ended = [None]
        renew_thread = None
        last_renewed = [time.monotonic()]
        lease_lock = threading.Lock()
        lease = request['lease_seconds']
        interval = min(5., lease / 3.)

        def renew_loop():
            while not stop.wait(interval):
                if cancel():
                    lease_lost.set()
                    self._close(record)
                    return
                try:
                    response = self._check_response(client.renew(identifier), record)
                    if response['state'] in TERMINAL:
                        ended[0] = response['state']
                        lease_lost.set()
                        return
                    with lease_lock:
                        last_renewed[0] = time.monotonic()
                except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                    with lease_lock:
                        expired = time.monotonic() - last_renewed[0] >= lease
                    if expired:
                        lease_lost.set()
                        self._close(record)
                        return

        try:
            if cancel():
                raise InterruptedError('External policy session cancelled')
            deadline = time.monotonic() + request['budgets']['startup_timeout_seconds']
            response, send = None, True
            # An ambiguous PUT is always queried before retrying. NOT_FOUND is
            # the sole permission to resend the exact same session id and body.
            while time.monotonic() < deadline:
                if cancel():
                    raise InterruptedError('External policy session cancelled')
                if ended[0]:
                    raise RuntimeError('External policy session became ' + ended[0])
                if lease_lost.is_set():
                    raise RuntimeError('External policy session lease was lost')
                try:
                    response = client.create(identifier, request) if send else client.query(identifier)
                    response = self._check_response(response, record)
                    send = False
                    if renew_thread is None:
                        with lease_lock:
                            last_renewed[0] = time.monotonic()
                        renew_thread = threading.Thread(target=renew_loop, daemon=True, name='external-policy-renew')
                        renew_thread.start()
                    if response['state'] in TERMINAL:
                        raise RuntimeError('External policy session became ' + response['state'])
                    if response['state'] == 'READY':
                        break
                except ExternalControlError as exc:
                    if not send and exc.status == 404:
                        send = True
                    else:
                        raise
                except (OSError, http.client.HTTPException):
                    send = False
                stop.wait(min(.1, max(0., deadline - time.monotonic())))
            else:
                raise TimeoutError('External policy session loading timed out')
            if ended[0]:
                raise RuntimeError('External policy session became ' + ended[0])
            if cancel() or lease_lost.is_set():
                raise InterruptedError('External policy session was cancelled or lost its lease')
            endpoint, token = response.get('endpoint'), response.get('token')
            if (not isinstance(endpoint, str) or not endpoint.startswith('127.0.0.1:')
                    or not endpoint[10:].isdigit() or not 1 <= int(endpoint[10:]) <= 65535
                    or not isinstance(token, str) or len(token) < 16
                    or response.get('protocol_version') != '2.0.0'):
                raise RuntimeError('External policy returned an invalid private inference endpoint')
            record['state'] = 'READY'
            self._save(record)
            result = {**clone(config), **request['budgets'], 'endpoint': endpoint, 'token': token,
                      'session_id': identifier, 'protocol_version': '2.0.0',
                      'manifest_sha256': request['model_version']['content_sha256'],
                      'weights_sha256': request['model_version']['descriptor']['weights_sha256'],
                      'budgets': request['budgets'], 'validation': response.get('validation', {}),
                      'startup_seconds': response.get('startup_seconds', 0),
                      'integration_plan_sha256': request['integration_plan']['sha256'],
                      'input_profile_id': request['model_version']['descriptor']['input_profile'],
                      'output_profile_id': request['model_version']['descriptor']['output_profile']}
            yield result
            if ended[0]:
                raise RuntimeError('External policy session became ' + ended[0] + ' during execution')
            if lease_lost.is_set():
                raise RuntimeError('External policy session lease was lost during execution')
        finally:
            stop.set()
            if renew_thread:
                renew_thread.join(timeout=client.timeout + 1)
            confirmed = self._close(record)
            with self.lock:
                self.active.discard(identifier)
            guard.close()
            if not confirmed:
                raise ExternalCleanupPending([identifier], service)
