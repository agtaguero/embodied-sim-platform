"""The dedicated origin preserves a browser's ticket if proxy sign-out fails."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time

import httpx
import pytest


def _nginx_command(config, sockets, fragments):
    image = os.environ.get("SIM_PLATFORM_TEST_NGINX_IMAGE")
    executable = os.environ.get("SIM_PLATFORM_TEST_NGINX")
    if image is None:
        nginx = executable or shutil.which("nginx")
        if not nginx:
            pytest.skip("Requires the project's Nginx runtime")
        return [nginx]
    if executable or not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise ValueError("Select a local Nginx executable or a pinned web image ID")
    if os.getuid() == 0:
        raise ValueError("Run the local container test as an unprivileged user")
    argv = ["docker", "create", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=64", "--memory=128m", "--cpus=1",
            "--user", f"{os.getuid()}:{os.getgid()}"]
    for path, mode in ((config, ""), (sockets, ""), (fragments, ",readonly")):
        if path.resolve() != path or not path.is_dir() or any(mark in str(path) for mark in (",", '"', "\n")):
            raise ValueError("Expected an ordinary local test mount")
        argv.extend(["--mount", f"type=bind,src={path},dst={path}{mode}"])
    return [*argv, "--entrypoint", "nginx", image]


def _start_nginx(stack, argv):
    if argv[:2] != ["docker", "create"]:
        process = subprocess.Popen(argv)
        stack.callback(process.wait, 5)
        stack.callback(process.terminate)
        return process

    # A slow Docker create is not a slow Nginx listener. Keep the exact ID even
    # if starting the container fails before the listener can be observed.
    container = subprocess.check_output(argv, text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{64}", container):
        raise ValueError("Docker did not return a test container ID")
    options = dict(check=True, stdout=subprocess.DEVNULL, timeout=60)
    stack.callback(subprocess.run, ["docker", "container", "rm", container], **options)
    stack.callback(subprocess.run, ["docker", "stop", "-t", "5", container], **options)
    subprocess.run(["docker", "start", container], **options)
    return None


@pytest.mark.parametrize("stage", ["start", "request"])
def test_failed_proxy_probe_releases_only_its_own_container(stage, monkeypatch):
    ident = "a" * 64
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if stage == "start" and argv[1] == "start":
            raise subprocess.TimeoutExpired(argv, 60)

    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: ident + "\n")
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.TimeoutExpired if stage == "start" else RuntimeError), ExitStack() as stack:
        _start_nginx(stack, ["docker", "create", "fixture"])
        raise RuntimeError("request failed")
    assert calls == [["docker", "start", ident], ["docker", "stop", "-t", "5", ident],
                     ["docker", "container", "rm", ident]]


@pytest.mark.parametrize("image", ["", "nginx:latest", "sha256:abcd", "sha256:" + "0" * 64 + " --extra"])
def test_image_selection_cannot_fall_back_or_pull(monkeypatch, tmp_path, image):
    monkeypatch.delenv("SIM_PLATFORM_TEST_NGINX", raising=False)
    monkeypatch.setenv("SIM_PLATFORM_TEST_NGINX_IMAGE", image)
    with pytest.raises(ValueError, match="pinned"):
        _nginx_command(tmp_path, tmp_path, tmp_path)


def test_explicit_executable_and_image_are_mutually_exclusive(monkeypatch, tmp_path):
    monkeypatch.setenv("SIM_PLATFORM_TEST_NGINX", "/opt/test/nginx")
    monkeypatch.delenv("SIM_PLATFORM_TEST_NGINX_IMAGE", raising=False)
    assert _nginx_command(tmp_path, tmp_path, tmp_path) == ["/opt/test/nginx"]
    monkeypatch.setenv("SIM_PLATFORM_TEST_NGINX_IMAGE", "sha256:" + "1" * 64)
    with pytest.raises(ValueError, match="pinned"):
        _nginx_command(tmp_path, tmp_path, tmp_path)


def test_browser_can_retry_store_failure_with_same_ticket(tmp_path):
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
        nginx = _nginx_command(tmp_path, Path(folder), fragments)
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
        process = _start_nginx(stack, [*nginx, "-e", str(tmp_path / "errors"), "-p", str(tmp_path),
                                       "-c", str(conf), "-g", "daemon off;"])
        deadline = time.monotonic() + 5
        while not front.exists():
            assert process is None or process.poll() is None
            assert time.monotonic() < deadline, "Nginx did not create the test listener"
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
