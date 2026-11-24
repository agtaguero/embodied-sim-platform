"""Local-origin middleware and static frontend delivery."""
from __future__ import annotations

import os
from ipaddress import ip_address
from starlette.datastructures import Headers
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from local_platform.execution_errors import VersionReadUnavailable
from local_platform.runs.constants import ROOT


class MetricsHostMiddleware(TrustedHostMiddleware):
    """Allow a monitor to scrape this replica at its own address."""

    def __init__(self, app, *, allowed_hosts, pod_ip):
        super().__init__(app, allowed_hosts=allowed_hosts)
        address = ip_address(pod_ip)
        self.pod_host = str(address) if address.version == 4 else f"[{address}]"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"] == "/metrics":
            hosts = Headers(scope=scope).getlist("host")
            if len(hosts) == 1:
                host = hosts[0]
                suffix = host.removeprefix(self.pod_host + ":")
                match_port = (suffix != host and 0 < len(suffix) <= 5 and suffix.isascii()
                              and suffix.isdigit() and 0 < int(suffix) <= 65535)
                if host == self.pod_host or match_port:
                    return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


def mount_local_middleware(app):
    @app.exception_handler(VersionReadUnavailable)
    async def unavailable_version(request: Request, exc: VersionReadUnavailable):
        return JSONResponse({"detail": "对象存储暂时无法读取固定版本，请稍后核对原记录"}, status_code=503)

    hosts = ["localhost", "127.0.0.1", "[::1]", "testserver"]
    for host in os.environ.get('SIM_PLATFORM_ALLOWED_HOSTS', '').split(','):
        host = host.strip()
        if not host:
            continue
        if '*' in host or '/' in host or any(character.isspace() for character in host):
            raise ValueError('SIM_PLATFORM_ALLOWED_HOSTS requires explicit hostnames')
        hosts.append(host)
    if pod_ip := os.environ.get("SIM_PLATFORM_POD_IP"):
        app.add_middleware(MetricsHostMiddleware, allowed_hosts=hosts, pod_ip=pod_ip)
    else:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PUT", "DELETE", "PATCH"} and origin:
            from urllib.parse import urlsplit
            parsed = urlsplit(origin)
            if parsed.netloc != request.headers.get("host") or parsed.scheme not in {"http", "https"}:
                return JSONResponse({"detail": "仅允许同源本地工作台请求"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def mount_frontend(app):
    dist = ROOT / "apps/web" / "dist"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        if not (dist / "index.html").exists():
            return JSONResponse({"detail": "前端尚未构建，请执行 scripts/setup/setup_local.sh", "api_docs": "/docs"}, status_code=503)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
