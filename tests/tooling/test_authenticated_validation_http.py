"""Acceptance tools authenticate JSON and media against the selected instance."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error

import pytest

from scripts.validation.http_client import PlatformHTTP, access_token
from scripts.validation import probe_robocasa_mimicgen, validate_generation_matrix
from tests.control_plane.authenticated import TEST_TOKEN

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def service():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.respond()

        def do_POST(self):
            self.respond()

        def respond(self):
            content = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            requests.append((self.path, dict(self.headers), content))
            if self.headers.get('Authorization') != 'Bearer ' + TEST_TOKEN:
                self.send_response(401)
                self.end_headers()
                return
            if self.path == '/redirect':
                self.send_response(302)
                self.send_header('Location', '/must-not-be-visited')
                self.end_headers()
                return
            if self.path == '/api/frame':
                data = b'\xff\xd8frame'
                code = 206 if self.headers.get('Range') == 'bytes=0-1' else 200
                if code == 206:
                    data = data[:2]
            else:
                data = json.dumps({'items': [], 'received': json.loads(content) if content else None}).encode()
                code = 200
            self.send_response(code)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_token_sources_select_the_target_instance_without_creating_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_DATA', str(tmp_path))
    monkeypatch.delenv('SIM_PLATFORM_AUTH_TOKEN')
    with pytest.raises(ValueError, match='target instance'):
        access_token()
    assert not (tmp_path / 'auth-token').exists()
    (tmp_path / 'auth-token').write_text(TEST_TOKEN + '\n')
    assert access_token() == TEST_TOKEN
    environment_token = 'environment-' + 'x' * 32
    monkeypatch.setenv('SIM_PLATFORM_AUTH_TOKEN', environment_token)
    assert access_token() == environment_token
    assert access_token(tmp_path / 'auth-token') == TEST_TOKEN
    (tmp_path / 'auth-token').write_text('invalid')
    with pytest.raises(ValueError, match='32'):
        access_token(tmp_path / 'auth-token')
    (tmp_path / 'auth-token').write_text(TEST_TOKEN + ' ' * 5000)
    with pytest.raises(ValueError, match='exceeds'):
        access_token(tmp_path / 'auth-token')


def test_json_media_and_range_requests_authenticate_without_following_redirects(service):
    url, requests = service
    client = PlatformHTTP(url)
    with client.open('/api/probe', body={'episodes': 1}, headers={'Idempotency-Key': 'one'}) as response:
        assert json.load(response)['received'] == {'episodes': 1}
    with client.open('/api/frame', headers={'Range': 'bytes=0-1'}) as response:
        assert response.status == 206 and response.read() == b'\xff\xd8'
    with pytest.raises(urllib.error.HTTPError) as error:
        client.open('/redirect')
    assert error.value.code == 302
    assert [request[0] for request in requests] == ['/api/probe', '/api/frame', '/redirect']
    assert requests[0][1]['Idempotency-Key'] == 'one'
    assert all(request[1]['Authorization'] == 'Bearer ' + TEST_TOKEN for request in requests)


def test_both_idle_checks_use_authenticated_requests(service, monkeypatch):
    url, requests = service
    monkeypatch.setattr(probe_robocasa_mimicgen.subprocess, 'check_output',
                        lambda command, **kwargs: '' if '--query-compute-apps' in command[1] else '0, 0, 0')
    validate_generation_matrix.live_idle(url)
    probe_robocasa_mimicgen.idle(url)
    assert [request[0] for request in requests] == [
        '/api/generations', '/api/runs', '/api/runs?status=running', '/api/runs?status=queued', '/api/generations']


@pytest.mark.parametrize('name', ['validate_benchmark_http', 'validate_media_http',
                                  'validate_generation_matrix', 'probe_robocasa_mimicgen'])
def test_cli_imports_shared_client_outside_repository_and_exposes_token_file(name, tmp_path):
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/validation' / (name + '.py')), '--help'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert '--auth-token-file' in result.stdout
