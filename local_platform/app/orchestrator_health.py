"""Read-only HTTP liveness and readiness for the independent orchestrator."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading


@contextmanager
def probes(controller, port, *, host="0.0.0.0"):
    if port is None:
        yield None
        return

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/metrics":
                from psycopg import Error
                from .orchestrator_metrics import render

                try:
                    body = render(controller)
                except (OSError, ValueError, Error):
                    self.send_error(503, "Metrics data unavailable")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path not in {"/livez", "/readyz"}:
                self.send_error(404)
                return
            value = controller.health()
            body = json.dumps(value).encode()
            healthy = value["live"] if self.path == "/livez" else value["ready"]
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer((host, int(port)), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, name="orchestrator-health", daemon=True)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()
