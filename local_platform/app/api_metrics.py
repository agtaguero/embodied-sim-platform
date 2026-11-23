"""Count responses and time to headers at the public and worker HTTP entry points."""

from collections import defaultdict
import threading
import time

from fastapi.responses import Response


def family(path):
    if path.startswith("/internal/v1/attempts/"):
        return "worker"
    if path.startswith("/api/v2/tasks"):
        return "tasks"
    if path.startswith(("/api/v2/artifacts", "/api/v2/artifact-uploads")):
        return "artifacts"
    if path.startswith("/api/"):
        return "domain"
    return "other"


class Requests:
    def __init__(self, app, counters, lock):
        self.app, self.counters, self.lock = app, counters, lock

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {"/metrics", "/livez", "/readyz"}:
            return await self.app(scope, receive, send)
        started = time.monotonic()
        group = family(scope["path"])
        recorded = False

        def observe(status):
            nonlocal recorded
            if not recorded:
                recorded = True
                with self.lock:
                    counter = self.counters[group, status]
                    counter[0] += 1
                    counter[1] += time.monotonic() - started

        async def respond(message):
            if message["type"] == "http.response.start":
                observe(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, respond)
        except Exception:
            observe(500)
            raise


def mount_request_metrics(app):
    counts = defaultdict(lambda: [0, 0.0])
    lock = threading.Lock()
    app.add_middleware(Requests, counters=counts, lock=lock)

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        with lock:
            samples = [(group, status, count, elapsed) for (group, status), (count, elapsed) in sorted(counts.items())]
        lines = ["# TYPE sim_platform_api_requests_total counter", "# TYPE sim_platform_api_response_header_seconds_sum counter"]
        for group, status, count, elapsed in samples:
            labels = f'{{route_family="{group}",status="{status}"}}'
            lines.append(f"sim_platform_api_requests_total{labels} {count}")
            lines.append(f"sim_platform_api_response_header_seconds_sum{labels} {elapsed:g}")
        return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
