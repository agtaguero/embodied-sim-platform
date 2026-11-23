"""Authenticated, ordered commands for one native capture process."""
import hmac
import hashlib
from functools import partial
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import signal
import subprocess
import threading
import time
from uuid import UUID

from local_platform.native.supervised_process import SupervisedProcess


# Finish may encode an entire episode after the last control step.
CAPTURE_FINISH_TIMEOUT_SECONDS = 60


COMMAND_PROTOCOL = "sim-platform-capture-command.v2"
issued_capture_command = ContextVar("issued_capture_command", default=None)


class CaptureResponseUnknown(RuntimeError):
    """Retry only the same command identity against the same authenticated worker."""



def command_token(attempt_token, session_id):
    # A command listener never accepts a worker callback bearer in protocol v2.
    return hmac.new(attempt_token.encode(), ("capture-command:" + session_id).encode(), hashlib.sha256).hexdigest()


class SessionConflict(RuntimeError):
    pass


def reap(process, *, timeout=5):
    """Terminate the entire owned session before returning its allocation."""
    if process is None:
        return
    if isinstance(process, SupervisedProcess):
        process.stop_and_reap(timeout=timeout)
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                break
            try:
                process.wait(timeout=timeout if sig == signal.SIGKILL else min(timeout, 1))
            except subprocess.TimeoutExpired:
                continue
        process.wait(timeout=timeout)
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            stream.close()


class CaptureSession:
    def __init__(self, command, *, cwd, environment, session_id, token, timeout=30,
                 startup_timeout=90, idle_seconds=10, max_seconds=3600, log=None, command_receipts=False,
                 supervision_receipt=None):
        if not token or timeout <= 0 or idle_seconds <= 0 or max_seconds <= 0:
            raise ValueError("Capture requires authentication and finite positive budgets")
        self.session_id, self.token, self.timeout = session_id, token, timeout
        self.command_receipts = command_receipts
        self.last_receipt = None
        if command_receipts:
            self.token = command_token(token, session_id)
        self.idle_seconds, self.deadline = idle_seconds, time.monotonic() + max_seconds
        self.last_contact = time.monotonic()
        self.lock, self.responses = threading.RLock(), queue.Queue(maxsize=2)
        self.close_lock = threading.Lock()
        self.sequence, self.terminal, self.failure = 0, False, None
        # A container entry point may be PID 1. Use the same dedicated child owner
        # as standalone capture, including its descendant cleanup receipt.
        launch = subprocess.Popen if supervision_receipt is None else partial(
            SupervisedProcess, receipt_path=supervision_receipt, discard_receipt=True)
        self.process = launch(command, cwd=cwd, env=environment, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=log or subprocess.DEVNULL, start_new_session=True,
            text=False, bufsize=0)
        self.reader = threading.Thread(target=self._read, daemon=True, name="cluster-capture-stream")
        self.reader.start()
        try:
            self.initial = self._receive(startup_timeout)
            if self.initial.get("ok") is not True or self.initial.get("terminal"):
                raise RuntimeError("Capture initialization failed")
            self.last_contact = time.monotonic()
        except BaseException:
            self.close("initialization_failed")
            raise

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(4 * 1024**2 + 1)
                if not line:
                    value = EOFError("Capture response stream ended")
                elif len(line) > 4 * 1024**2 or not line.endswith(b"\n"):
                    value = ValueError("Capture response exceeded its packet budget")
                else:
                    value = json.loads(line, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite capture response")))
                    if not isinstance(value, dict):
                        raise ValueError("Capture response must be an object")
                try:
                    self.responses.put(value, timeout=1)
                except queue.Full:
                    self.failure = "unexpected_response_backlog"
                    return
                if isinstance(value, Exception):
                    return
        except Exception as exc:
            try:
                self.responses.put(exc, timeout=1)
            except queue.Full:
                self.failure = "response_stream_failed"

    def _receive(self, timeout):
        try:
            value = self.responses.get(timeout=min(timeout, max(.001, self.deadline - time.monotonic())))
        except queue.Empty as exc:
            raise TimeoutError("Capture response is ambiguous; the session cannot retry a command") from exc
        if isinstance(value, Exception):
            raise value
        return value

    def command(self, request):
        with self.lock:
            fields = {"session_id", "sequence", "operation", "input"}
            if self.command_receipts:
                fields.update({"command_id", "expected_revision"})
            if (not isinstance(request, dict) or set(request) - fields or request.get("session_id") != self.session_id
                    or type(request.get("sequence")) is not int):
                raise SessionConflict("Capture command belongs to a different session or protocol")
            if self.command_receipts:
                key = request.get("command_id")
                if not isinstance(key, str) or str(UUID(key)) != key or type(request.get("expected_revision")) is not int:
                    raise ValueError("Capture command requires a UUID and expected revision")
                if self.last_receipt is not None and key == self.last_receipt[0]["command_id"]:
                    if request != self.last_receipt[0]:
                        raise SessionConflict("Same capture command ID has different input")
                    return self.last_receipt[1]
                if request["expected_revision"] != self.sequence:
                    raise SessionConflict("Capture command revision is no longer current")
            if self.terminal or self.failure:
                raise SessionConflict("Capture session has ended")
            if request["sequence"] != self.sequence + 1:
                raise SessionConflict("Capture requires the exact next session sequence; commands are never retried")
            operation = request.get("operation")
            if operation not in {"step", "heartbeat", "finish"} or (operation == "step") != ("input" in request):
                raise ValueError("Invalid capture operation")
            self.check_lifetime()
            packet = {key: request[key] for key in ("operation", "input") if key in request}
            payload = json.dumps(packet, allow_nan=False, separators=(",", ":")).encode() + b"\n"
            if len(payload) > 4096:
                raise ValueError("Capture input exceeds its packet budget")
            # Advance before writing: partial writes and lost responses are ambiguous.
            self.sequence = request["sequence"]
            self.last_contact = time.monotonic()
            try:
                self.process.stdin.write(payload)
                self.process.stdin.flush()
                response = self._receive(CAPTURE_FINISH_TIMEOUT_SECONDS if operation == "finish" else self.timeout)
                with self.close_lock:
                    if self.terminal:
                        raise SessionConflict("Capture session has ended")
                    if response.get("terminal") or operation == "finish":
                        reap(self.process)
                        self.terminal = True
                    self.last_contact = time.monotonic()
                reply = {"session_id": self.session_id, "sequence": self.sequence, "response": response}
                if self.command_receipts:
                    reply["command_id"] = key
                    self.last_receipt = (dict(request), reply)
                return reply
            except BaseException:
                self.close("ambiguous_command")
                raise

    def check_lifetime(self):
        # The active command owns its stdout reply (which can arrive just before
        # the child exits); _receive enforces its timeout and wall deadline.
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.terminal:
                return
            now = time.monotonic()
            if now >= self.deadline or now - self.last_contact >= self.idle_seconds:
                self.close("capture_deadline_or_disconnect")
                raise TimeoutError("Capture session deadline or client heartbeat expired")
            if self.failure or self.process.poll() is not None:
                self.close(self.failure or "capture_process_exited")
                raise RuntimeError("Capture process is unavailable")
        finally:
            self.lock.release()

    def close(self, reason="cancelled"):
        # Cancellation must interrupt an in-flight response wait, not queue
        # behind its sequencing lock for the entire model timeout.
        with self.close_lock:
            self.terminal = True
            self.failure = self.failure or reason
            reap(self.process)


class CaptureHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address, session):
        self.session = session
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, CaptureHandler)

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


class CaptureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.connection.settimeout(35)
        session = self.server.session
        authorization = self.headers.get("Authorization", "")
        if not hmac.compare_digest(authorization, "Bearer " + session.token):
            self._reply(401, {"error": "unauthorized"})
            return
        if self.path != "/commands":
            self._reply(404, {"error": "unknown operation"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 8192 or self.headers.get("Transfer-Encoding"):
                raise ValueError("Invalid capture request size")
            request = json.loads(self.rfile.read(length))
            response = session.command(request)
        except SessionConflict as exc:
            self._reply(409, {"error": str(exc)})
        except (ValueError, TypeError) as exc:
            self._reply(422, {"error": str(exc)})
        except Exception as exc:
            self._reply(503, {"error": str(exc), "terminal": True})
        else:
            self._reply(200, response)

    def _reply(self, status, value):
        body = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # An executed command with an unacknowledged reply is terminal.
            if not self.server.session.command_receipts:
                self.server.session.close("response_delivery_failed")
