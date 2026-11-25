"""The dedicated origin preserves a browser's ticket if proxy sign-out fails."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time

import httpx
import pytest


def test_browser_can_retry_store_failure_with_same_ticket(tmp_path):
    nginx = os.environ.get("SIM_PLATFORM_TEST_NGINX") or shutil.which("nginx")
    if not nginx:
        pytest.skip("Requires the project's Nginx runtime")
    fragments = Path(__file__).resolve().parents[2] / "config/kubernetes/session-only"
    # Keep Unix socket names below the platform limit even for long pytest paths.
    requests = []

    class IdentityProxy(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Cookie")))
            recovering = len(requests) == 1
            self.send_response(500 if recovering else 302)
            self.send_header("Set-Cookie", "fixture=; Path=/; Max-Age=0; HttpOnly")
            if not recovering:
                self.send_header("Location", "/signed-out")
            self.end_headers()

        def log_message(self, *args):
            pass

    with tempfile.TemporaryDirectory(prefix="logout-", dir="/tmp") as folder, ExitStack() as stack:
        front, upstream = (Path(folder) / name for name in ("front", "upstream"))
        server = stack.enter_context(socketserver.UnixStreamServer(str(upstream), IdentityProxy))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        conf = tmp_path / "nginx.conf"
        conf.write_text(
            f"pid {tmp_path}/pid; error_log {tmp_path}/errors; events {{}} http {{ access_log off; "
            + " ".join(f"{key}_temp_path {tmp_path}/{key};" for key in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
            + f" upstream identity {{ server unix:{upstream}; }} server {{ listen unix:{front}; "
            + f"include {fragments}/retry.server.conf; location = /oauth2/sign_out {{ "
            + f"include {fragments}/sign-out.location.conf; proxy_pass http://identity; }} location / {{ return 404; }} }} }}"
        )
        process = subprocess.Popen([nginx, "-e", str(tmp_path / "errors"), "-p", str(tmp_path), "-c", str(conf), "-g", "daemon off;"])
        stack.callback(process.wait, 5)
        stack.callback(process.terminate)
        deadline = time.monotonic() + 5
        while not front.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(.025)
        client = stack.enter_context(httpx.Client(transport=httpx.HTTPTransport(uds=str(front)), base_url="http://fixture.test"))
        client.cookies.set("fixture", "test-ticket", domain="fixture.test", path="/")
        failed = client.get("/oauth2/sign_out")
        assert failed.status_code == 503 and "重试退出" in failed.text
        assert "set-cookie" not in failed.headers
        complete = client.get("/oauth2/sign_out")
        assert complete.status_code == 302 and complete.headers["location"] == "/signed-out"
        assert "Max-Age=0" in complete.headers["set-cookie"]
        assert requests == [("/oauth2/sign_out", "fixture=test-ticket")] * 2
        assert client.cookies.get("fixture") is None
