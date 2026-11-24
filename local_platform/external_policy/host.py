"""User-owned, authenticated loopback policy host with isolated leased workers.

Run with ``python -m local_platform.external_policy.host --config PRIVATE_JSON``.
Only the private operator config can select executable code or model paths.
HTTP callers choose an immutable version and physical IO session, never a factory.
"""
from __future__ import annotations

import argparse
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import uuid

from local_platform.native.environment import allowed_environment

from .protocol import (MAX_JSON_BYTES, TERMINAL, auth_token, canonical, checked_request,
                       clone, digest, private_directory, read_private, session_id, write_private)
from .processes import RECEIPT_SCHEMA, SUPERVISION_SCHEMA, cleanup_binding


# Time a control request waits for a stopped session's cleanup receipt.
CLEANUP_WAIT_SECONDS = 1.7


class ControlFailure(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


class SessionHost:
    """One host epoch owns only Popen handles created by this exact instance."""
    def __init__(self, config):
        from local_platform.integration.external_bindings import validate_descriptor
        self.descriptor = validate_descriptor(config['descriptor'])
        self.token = auth_token(config['auth_env'])
        self.directory = private_directory(config['state_directory']).resolve()
        self.guard = (self.directory / 'host.lock').open('a+')
        os.chmod(self.directory / 'host.lock', 0o600)
        try:
            fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.guard.close()
            raise RuntimeError('External policy state is already owned by another host') from None
        self.config = clone(config)
        self.epoch = uuid.uuid4().hex
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.records, self.processes, self.deadlines = {}, {}, {}
        self.lifetimes = {}
        self.saved_stop_intents = {}
        self.threads = []
        self.max_sessions = config.get('max_active_sessions', 8)
        self.max_records = config.get('max_session_records', 10000)
        if (type(self.max_sessions) is not int or not 1 <= self.max_sessions <= 128
                or type(self.max_records) is not int or not self.max_sessions <= self.max_records <= 100000):
            self.guard.close()
            raise ValueError('Invalid host session capacity')
        if (not isinstance(config.get('adapter_factory'), str)
                or not re.fullmatch(r'[A-Za-z_][\w.]*:[A-Za-z_]\w*', config['adapter_factory'])):
            self.guard.close()
            raise ValueError('Host adapter_factory must be module:callable')
        if not isinstance(config.get('adapter_config', {}), dict):
            self.guard.close()
            raise ValueError('Host adapter_config must be an object')
        # Workers get the platform allowlist; any other variable an adapter needs
        # (for example a model hub credential) is named here and checked at start.
        passed = config.get('pass_env', [])
        if (not isinstance(passed, list) or len(set(passed)) != len(passed)
                or not all(isinstance(name, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', name) for name in passed)
                or config['auth_env'] in passed):
            self.guard.close()
            raise ValueError('Host pass_env must list distinct variable names other than auth_env')
        missing = [name for name in passed if name not in os.environ]
        if missing:
            self.guard.close()
            raise ValueError('Host pass_env variables are not set: ' + ', '.join(missing))
        self.worker_environment = {name: os.environ[name] for name in passed}
        try:
            for path in sorted(self.directory.glob('session-*.json')):
                record = read_private(path)
                identifier = session_id(record['id'])
                if path.name != 'session-' + identifier + '.json':
                    raise ValueError('Session journal identity mismatch')
                self.records[identifier] = record
                legacy_uncertain = (not record.get('supervision') and record['state'] == 'FAILED'
                                    and record.get('error') == 'host_restarted' and record.get('request') is not None)
                if (record['state'] not in TERMINAL or record.get('terminal_intent') or legacy_uncertain
                        or record.get('supervision') and not self._cleanup_confirmed(record)):
                    # A new host never signals historical PIDs or treats an
                    # absent Popen handle as proof that its worker tree exited.
                    record.update(state='STARTING', terminal_intent=record.get('terminal_intent', 'FAILED'),
                                  error='host_restarted', ready=None)
                    record.pop('token', None)
                    self._save(record)
                    self._terminal(identifier, record['terminal_intent'])
                else:
                    self._remove_private_worker_files(identifier)
        except BaseException:
            self.guard.close()
            raise
        self.sweeper = threading.Thread(target=self._sweep, daemon=True, name='external-policy-expiry')
        self.sweeper.start()

    def _path(self, identifier):
        return self.directory / ('session-' + identifier + '.json')

    def _save(self, record):
        write_private(self._path(record['id']), record)

    def _remove_private_worker_files(self, identifier):
        for suffix in ('config', 'ready', 'worker-config', 'worker-ready'):
            (self.directory / (identifier + '.' + suffix + '.json')).unlink(missing_ok=True)

    def _cleanup_confirmed(self, record):
        try:
            binding = cleanup_binding(record)
            path = self.directory / (record['id'] + '.supervisor.lock')
            with path.open('a+') as guard:
                path.chmod(0o600)
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                receipt_path = self.directory / (record['id'] + '.cleanup.json')
                if receipt_path.exists():
                    receipt = read_private(receipt_path)
                    return receipt == {'schema': RECEIPT_SCHEMA, 'identity': binding, 'cleanup_complete': True}
                # Before authorization, a free inherited lock proves that no
                # delayed supervisor can still receive permission to start.
                if record['supervision']['phase'] == 'prepared':
                    return True
                # The supervisor durably writes its worker config before it can
                # spawn a worker. With its lock released and no config, it exited
                # (for example during its own startup) without starting anything.
                return not (self.directory / (record['id'] + '.worker-config.json')).exists()
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _await_terminal(self, identifiers):
        """Wait for requested stops, taking the host lock only for each attempt."""
        deadline = time.monotonic() + CLEANUP_WAIT_SECONDS
        remaining = set(identifiers)
        while True:
            with self.lock:
                remaining = {identifier for identifier in remaining if not self._finish(identifier)}
            if not remaining or time.monotonic() >= deadline:
                return remaining
            time.sleep(.02)

    def _view(self, record):
        request = record.get('request')
        result = {'id': record['id'], 'state': record['state'], 'host_epoch': record['host_epoch'],
                  'request_sha256': record.get('request_sha256'), 'expires_at': record.get('expires_at')}
        if request is not None:
            result.update(model_version=request['model_version'], scope=request['scope'], binding=request['binding'],
                          integration_plan_sha256=request['integration_plan']['sha256'], budgets=request['budgets'])
        if record.get('terminal_intent'):
            # Durable stop intent is not a release receipt.
            result.update(state='STARTING', closing=True)
        elif record['state'] == 'READY':
            ready = record['ready']
            result.update({key: ready[key] for key in ('endpoint', 'protocol_version', 'validation', 'startup_seconds')})
            result['token'] = record['token']
        if record.get('error') and result['state'] != 'READY':
            result['error'] = record['error']
        return clone(result)

    def create(self, identifier, raw):
        session_id(identifier)
        request_hash = digest(raw)
        with self.lock:
            if identifier in self.records:
                record = self.records[identifier]
                if record.get('request_sha256') not in {None, request_hash}:
                    raise ControlFailure(409, 'conflict')
                if record.get('terminal_intent'):
                    self._terminal(identifier, record['terminal_intent'])
                # DELETE-before-PUT tombstones intentionally have no payload.
                return self._view(record)
            if self.stopped.is_set():
                raise ControlFailure(503, 'closed')
            request = checked_request(raw, self.descriptor)
            if len(self.records) >= self.max_records or len(self.processes) >= self.max_sessions:
                raise ControlFailure(429, 'capacity')
            if sum(x['state'] not in TERMINAL for x in self.records.values()) >= self.max_sessions:
                raise ControlFailure(429, 'capacity')
            record = {'id': identifier, 'state': 'STARTING', 'request': request,
                      'request_sha256': request_hash, 'host_epoch': self.epoch,
                      'expires_at': time.time() + request['lease_seconds'],
                      'token': secrets.token_urlsafe(32), 'ready': None,
                      'supervision': {'schema': SUPERVISION_SCHEMA, 'nonce': uuid.uuid4().hex, 'phase': 'prepared'}}
            self._save(record)
            self.records[identifier] = record
            self.deadlines[identifier] = time.monotonic() + request['lease_seconds']
            thread = threading.Thread(target=self._load, args=(identifier,), daemon=True, name='external-policy-load')
            self.threads.append(thread)
            thread.start()
            return self._view(record)

    def query(self, identifier):
        session_id(identifier)
        with self.lock:
            if identifier not in self.records:
                raise ControlFailure(404, 'not_found')
            record = self.records[identifier]
            if record.get('terminal_intent'):
                self._terminal(identifier, record['terminal_intent'])
            return self._view(record)

    def renew(self, identifier):
        session_id(identifier)
        with self.lock:
            if identifier not in self.records:
                raise ControlFailure(404, 'not_found')
            record = self.records[identifier]
            if record.get('terminal_intent'):
                closing, required = record['terminal_intent'], True
            elif record['state'] not in TERMINAL and time.monotonic() >= self.deadlines[identifier]:
                closing, required = 'EXPIRED', False
            else:
                if record['state'] not in TERMINAL:
                    lease = record['request']['lease_seconds']
                    self.deadlines[identifier] = time.monotonic() + lease
                    record['expires_at'] = time.time() + lease
                    self._save(record)
                return self._view(record)
            done = self._terminal(identifier, closing)
            waiting = not done and identifier in self.processes
        if waiting:
            done = not self._await_terminal([identifier])
        with self.lock:
            if required and not done:
                raise ControlFailure(503, 'closed')
            return self._view(self.records[identifier])

    def delete(self, identifier):
        session_id(identifier)
        with self.lock:
            if identifier not in self.records:
                if len(self.records) >= self.max_records:
                    raise ControlFailure(429, 'capacity')
                record = {'id': identifier, 'state': 'CLOSED', 'request': None,
                          'request_sha256': None, 'host_epoch': self.epoch}
                self._save(record)
                self.records[identifier] = record
                return self._view(record)
            if self.records[identifier]['state'] in TERMINAL and identifier not in self.processes:
                return self._view(self.records[identifier])
            done = self._terminal(identifier, 'CLOSED')
            waiting = not done and identifier in self.processes
        if waiting:
            done = not self._await_terminal([identifier])
        with self.lock:
            if not done:
                raise ControlFailure(503, 'closed')
            return self._view(self.records[identifier])

    def _terminal(self, identifier, state, error=None):
        """Record stop intent, then make one non-blocking attempt to confirm cleanup.

        Callers hold the host lock. Waiting for a supervisor happens outside it
        (_await_terminal) or in the sweeper, so one slow cleanup never stalls the
        control requests of other sessions.
        """
        record = self.records[identifier]
        record['terminal_intent'] = record.get('terminal_intent', state)
        record['ready'] = None
        record.pop('token', None)
        if error:
            record['error'] = error
        # EOF asks the independent supervisor to reclaim its entire child tree.
        # Only its bound durable receipt (or never-authorized proof) can release.
        intent = (record['terminal_intent'], record.get('error'))
        if self.saved_stop_intents.get(identifier) != intent:
            try:
                self._save(record)
                self.saved_stop_intents[identifier] = intent
            except OSError:
                # Stop still proceeds. The next reconciliation retries the write.
                self.saved_stop_intents.pop(identifier, None)
        fd = self.lifetimes.pop(identifier, None)
        if fd is not None:
            os.close(fd)
        return self._finish(identifier)

    def _finish(self, identifier):
        """Turn a stop intent into a terminal record once its receipt is confirmed."""
        record = self.records[identifier]
        if not record.get('terminal_intent'):
            return record['state'] in TERMINAL and identifier not in self.processes
        if not self._cleanup_confirmed(record):
            return False
        process = self.processes.get(identifier)
        if process is not None:
            if process.poll() is None:
                return False
            self.processes.pop(identifier, None)
        terminal = {**record, 'state': record['terminal_intent']}
        terminal.pop('terminal_intent')
        try:
            self._save(terminal)
        except OSError:
            return False
        record.clear()
        record.update(terminal)
        self.saved_stop_intents.pop(identifier, None)
        self.deadlines.pop(identifier, None)
        self._remove_private_worker_files(identifier)
        return True

    def _load(self, identifier):
        started = time.monotonic()
        try:
            with self.lock:
                record = self.records[identifier]
                if record['state'] != 'STARTING' or record.get('terminal_intent'):
                    return
                request = record['request']
                worker = {'adapter_factory': self.config['adapter_factory'],
                          'adapter_config': self.config.get('adapter_config', {}),
                          'request': request, 'token': record['token'], 'host_epoch': self.epoch,
                          'session_id': identifier}
                config_path = self.directory / (identifier + '.config.json')
                ready_path = self.directory / (identifier + '.ready.json')
                write_private(config_path, {'identity': cleanup_binding(record), 'worker': worker,
                    'worker_python': self.config.get('worker_python', sys.executable),
                    'working_directory': self.config.get('working_directory', str(Path(__file__).resolve().parents[2])),
                    'pass_env': list(self.worker_environment), 'auth_env': self.config['auth_env']})
                env = allowed_environment()
                env.update(self.worker_environment)
                env.pop(self.config['auth_env'], None)
                lock_path = self.directory / (identifier + '.supervisor.lock')
                with lock_path.open('a+') as launch_lock:
                    lock_path.chmod(0o600)
                    fcntl.flock(launch_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    read_fd, write_fd = os.pipe()
                    try:
                        command = [sys.executable, '-u', '-m', 'local_platform.external_policy.supervisor',
                            '--config', str(config_path), '--lifetime-fd', str(read_fd),
                            '--lock-fd', str(launch_lock.fileno())]
                        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=env, cwd=Path(__file__).resolve().parents[2],
                            start_new_session=True, close_fds=True, pass_fds=(read_fd, launch_lock.fileno()))
                        self.processes[identifier] = process
                        self.lifetimes[identifier] = write_fd
                        authorized = {**record, 'supervision': {**record['supervision'], 'phase': 'start_authorized'}}
                        self._save(authorized)
                        record.update(authorized)
                        os.write(write_fd, b'1')
                    finally:
                        os.close(read_fd)
                        if identifier not in self.lifetimes:
                            os.close(write_fd)
            while not self.stopped.wait(.05):
                with self.lock:
                    record = self.records[identifier]
                    if record['state'] in TERMINAL:
                        return
                    if record.get('terminal_intent'):
                        continue
                    if record['state'] == 'READY':
                        return
                    if process.poll() is not None:
                        self._terminal(identifier, 'FAILED', 'worker_failed')
                        return
                    if time.monotonic() - started > request['budgets']['startup_timeout_seconds']:
                        self._terminal(identifier, 'FAILED', 'startup_timeout')
                        return
                    if ready_path.exists():
                        ready = read_private(ready_path)
                        version = request['model_version']
                        if (ready.get('host_epoch') != self.epoch or ready.get('session_id') != identifier
                                or ready.get('supervisor_pid') != process.pid or ready.get('supervision') != cleanup_binding(record)
                                or ready.get('manifest_sha256') != version['content_sha256']
                                or ready.get('weights_sha256') != self.descriptor['weights_sha256']
                                or ready.get('integration_plan_sha256') != request['integration_plan']['sha256']
                                or ready.get('protocol_version') != '2.0.0'):
                            raise ValueError('Worker identity mismatch')
                        record.update(state='READY', ready=ready)
                        self._save(record)
                        ready_path.unlink(missing_ok=True)
        except Exception:
            with self.lock:
                if self.records[identifier]['state'] not in TERMINAL:
                    self._terminal(identifier, 'FAILED', 'worker_failed')

    def _sweep(self):
        while not self.stopped.wait(.1):
            with self.lock:
                for identifier, record in list(self.records.items()):
                    if record['state'] in TERMINAL:
                        continue
                    if record.get('terminal_intent'):
                        self._terminal(identifier, record['terminal_intent'])
                        continue
                    process = self.processes.get(identifier)
                    if time.monotonic() >= self.deadlines[identifier]:
                        self._terminal(identifier, 'EXPIRED')
                    elif process is not None and process.poll() is not None:
                        self._terminal(identifier, 'FAILED', 'supervisor_exited')

    def close(self):
        self.stopped.set()
        with self.lock:
            # Ask every supervisor to stop first, then wait for all of them together.
            waiting = [identifier for identifier, record in list(self.records.items())
                       if record['state'] not in TERMINAL and not self._terminal(identifier, 'CLOSED')]
        pending = self._await_terminal(waiting) if waiting else set()
        if self.processes or pending:
            raise RuntimeError('External policy session cleanup has not been confirmed')
        self.sweeper.join(timeout=3)
        for thread in self.threads:
            thread.join(timeout=3)
        self.guard.close()


class ControlHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, host):
        if address[0] != '127.0.0.1':
            raise ValueError('External policy host may only listen on 127.0.0.1')
        self.host = host
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, ControlHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class ControlHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *_):
        pass  # Never include private credentials, session payloads, or paths in logs.

    def _reply(self, status, value):
        payload = canonical(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True

    def _handle(self):
        try:
            authorization = self.headers.get('Authorization', '')
            if not hmac.compare_digest(authorization, 'Bearer ' + self.server.host.token):
                raise ControlFailure(401, 'unauthorized')
            length = int(self.headers.get('Content-Length', '0'))
            if self.headers.get('Transfer-Encoding') or not 0 <= length <= MAX_JSON_BYTES:
                raise ValueError()
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError()
            payload = json.loads(raw) if raw else None
            path = self.path
            if self.command == 'GET' and path == '/v1/model':
                result = self.server.host.descriptor
            else:
                match = re.fullmatch(r'/v1/sessions/([A-Za-z0-9_-]{16,96})(/renew)?', path)
                if not match:
                    raise ControlFailure(404, 'not_found')
                identifier, renew = match.groups()
                if self.command == 'PUT' and not renew:
                    result = self.server.host.create(identifier, payload)
                elif self.command == 'GET' and not renew:
                    result = self.server.host.query(identifier)
                elif self.command == 'DELETE' and not renew:
                    result = self.server.host.delete(identifier)
                elif self.command == 'POST' and renew and payload == {}:
                    result = self.server.host.renew(identifier)
                else:
                    raise ControlFailure(405, 'invalid_request')
            self._reply(200, result)
        except ControlFailure as exc:
            self._reply(exc.status, {'error': exc.code})
        except (ValueError, KeyError, TypeError, RecursionError):
            self._reply(400, {'error': 'invalid_request'})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            self._reply(500, {'error': 'internal_error'})

    do_GET = do_PUT = do_POST = do_DELETE = _handle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--ready-file', type=Path)
    args = parser.parse_args()
    config = read_private(args.config)
    host = SessionHost(config)
    server = ControlHTTPServer(('127.0.0.1', config.get('port', 0)), host)
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if args.ready_file:
            write_private(args.ready_file, {'endpoint': f'http://127.0.0.1:{server.server_port}', 'pid': os.getpid(),
                                           'host_epoch': host.epoch})
        stopped.wait()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        host.close()
        if args.ready_file:
            args.ready_file.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
