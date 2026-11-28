"""Invited project ingress. OAuth2 Proxy is its exclusive caller over a private Unix socket."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
from queue import Empty, LifoQueue
import re
import tempfile
from threading import Event, Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from local_platform.identity import registration
from local_platform.identity.session_pages import login_page, session_page
from local_platform.persistence.postgres import connect

REQUEST_HEADERS = {
    "accept",
    "content-type",
    "content-length",
    "range",
    "if-range",
    "if-none-match",
    "if-modified-since",
    "idempotency-key",
    "x-capture-revision",
    "x-capture-token",
}
RESPONSE_HEADERS = {
    "content-type",
    "content-length",
    "content-disposition",
    "content-encoding",
    "accept-ranges",
    "content-range",
    "etag",
    "last-modified",
    "retry-after",
    "idempotency-status",
    "preference-applied",
    "x-content-type-options",
    "x-log-cursor",
}
METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"}
TRIAL_MODE = "trial_read_only"
TRIAL_READ_PATHS = {"/api/overview", "/api/runs"}
IMPORT_TRIAL = "trial_dataset_import"
IMPORT_TRIAL_BYTES = 64 * 1024
DATASET_IMPORT_PATH = "/api/datasets/import"
IMPORT_STATUS_PREFIX = "/api/dataset-imports/"
IMPORT_TRIAL_READ_PATH = re.compile(
    r"/api/(?:overview|data-asset-sources|data-assets/(?:browse|data-asset-[a-f0-9]{32})"
    r"|data-asset-versions/data-version-[a-f0-9]{32}|dataset-imports/import-[a-f0-9]{64}"
    r"|datasets/dataset-[a-f0-9]{16,32}(?:/episodes/[A-Za-z0-9_-]{1,80}(?:/frame)?)?)"
)


def origin(value, *, tls):
    url = urlsplit(value)
    schemes = {"https"} if tls else {"http", "https"}
    if (
        url.scheme not in schemes
        or not url.hostname
        or url.username
        or url.password
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
        or not url.netloc.isascii()
    ):
        raise ValueError("Configure an explicit origin for each project")
    return url.scheme + "://" + url.netloc.lower()


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    origin: str
    upstream: str
    object_origin: str | None
    authority_id: str
    token: str
    max_upload: int
    session_only_landing: bool = False
    allow_import_trial: bool = False
    public_registration: bool = False


@dataclass(frozen=True)
class Route:
    name: str
    methods: frozenset
    pattern: re.Pattern
    registration_only: bool = False


def settings(path):
    data = json.loads(Path(path).read_bytes())
    issuer = data["issuer"]
    parts = urlsplit(issuer)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Expected the configured TLS OIDC issuer")
    projects = {}
    for row in data["projects"]:
        identity = row["id"]
        if not re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", identity):
            raise ValueError("Invalid project ID")
        token = Path(row["token_file"]).read_text().strip()
        if len(token) < 32 or any(c.isspace() for c in token):
            raise ValueError("Missing upstream credential")
        project = Project(
            identity,
            row["name"],
            origin(row["origin"], tls=True),
            origin(row["upstream"], tls=False),
            origin(row["object_origin"], tls=False) if row.get("object_origin") else None,
            str(UUID(row["authority_id"])),
            token,
            row["max_upload_bytes"],
            row.get("session_only_landing", False),
            row.get("allow_import_trial", False),
            row.get("public_registration", False),
        )
        if type(project.public_registration) is not bool:
            raise ValueError("Expected a boolean public_registration setting")
        if type(project.session_only_landing) is not bool or type(project.allow_import_trial) is not bool:
            raise ValueError("Expected boolean session_only_landing and allow_import_trial settings")
        if type(project.max_upload) is not int or project.max_upload <= 0:
            raise ValueError("Expected a positive project upload limit")
        host = urlsplit(project.origin).netloc
        if host in projects or any(
            p.id == identity or p.authority_id == project.authority_id or p.upstream == project.upstream
            for p in projects.values()
        ):
            raise ValueError("Each project must have its own origin, upstream and durable authority")
        projects[host] = project
    routes = []
    for row in data["routes"]:
        methods = frozenset(row["methods"])
        if not methods or not methods <= METHODS or not re.fullmatch(r"[a-z][a-z0-9.-]{0,63}", row["name"]):
            raise ValueError("Invalid invited route")
        registration_only = row.get("registration_only", False)
        if type(registration_only) is not bool:
            raise ValueError("Expected a boolean registration_only setting")
        routes.append(Route(row["name"], methods, re.compile(row["pattern"]), registration_only))
    capacity = data.get("directory_max_connections", 4)
    if type(capacity) is not int or capacity < 1:
        raise ValueError("Expected a positive directory connection limit per gateway process")
    return issuer, Path(data["directory_credential_file"]), projects, routes, capacity


def workbench_reconnecting():
    # Only the authenticated HTML document probes its own entry point. A new
    # navigation preserves the fragment and passes through membership again.
    return HTMLResponse(
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>工作台正在重新连接</title>
<h1>工作台正在重新连接</h1><p id="status" role="status">正在等待项目服务恢复。</p>
<button id="retry" type="button">刷新当前页面</button>
<script>
document.getElementById("retry").addEventListener("click", () => location.reload());
(async () => {
  for (const delay of [1000, 2000, 3000, 4000, 5000]) {
    await new Promise(resolve => setTimeout(resolve, delay));
    try {
      const response = await fetch("/", {method: "HEAD", mode: "same-origin",
        cache: "no-store", redirect: "manual", signal: AbortSignal.timeout(2500)});
      if (response.ok || response.type === "opaqueredirect" || [401, 403, 404].includes(response.status)) {
        location.reload();
        return;
      }
    } catch {}
  }
  document.getElementById("status").textContent = "服务尚未恢复。可以稍后刷新当前页面。";
})();
</script></html>""",
        status_code=503,
        headers={"Cache-Control": "private, no-store", "Retry-After": "2", "Referrer-Policy": "no-referrer"},
    )


class DirectoryUnavailable(HTTPException):
    """A directory operation could not run, including the audit itself."""


class DirectoryMaintenance(DirectoryUnavailable):
    def __init__(self):
        super().__init__(503, "项目邀请目录正在维护，请稍后重试", headers={"Retry-After": "5"})


def uncertain_write(receipt, *, upstream_status=None, location=None, detail=None):
    request_id = str(receipt)
    headers = {"x-workbench-request-id": request_id, "cache-control": "private, no-store"}
    detail = detail or "写操作结果待确认，请先读回原操作。"
    content = {"detail": f"{detail}核对编号 {request_id}", "request_id": request_id}
    if upstream_status is not None:
        content["upstream_status"] = upstream_status
    if location:
        headers["location"] = location
    return JSONResponse(content, status_code=503, headers=headers)


class DirectoryConnections:
    """Borrow a session only for one fenced directory transaction."""

    def __init__(self, credential, capacity):
        self.credential = credential
        self.capacity = capacity
        self.slots = LifoQueue(maxsize=capacity)
        self.closing = Event()
        self.return_lock = Lock()
        for _ in range(capacity):
            self.slots.put_nowait(None)

    @contextmanager
    def connection(self):
        from psycopg import OperationalError
        from psycopg.errors import LockNotAvailable, QueryCanceled
        from psycopg.pq import TransactionStatus

        if self.closing.is_set():
            raise DirectoryMaintenance()
        try:
            previous = self.slots.get(timeout=2)
        except Empty:
            raise DirectoryUnavailable(503, "项目邀请目录连接繁忙，请稍后重试", headers={"Retry-After": "2"}) from None
        db = previous[1] if previous else None
        returned = None
        try:
            if self.closing.is_set():
                raise DirectoryMaintenance()
            stat = self.credential.stat()
            identity = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            if previous and (previous[0] != identity or monotonic() - previous[2] >= 60):
                db.close()
            if db is not None and not db.closed:
                try:
                    with db.transaction():
                        db.execute("SET LOCAL statement_timeout = '2s'")
                        db.execute("SELECT 1")
                except (OperationalError, QueryCanceled):
                    db.close()
            if db is None or db.closed:
                db = connect(self.credential, connect_timeout=5, keepalives=1, keepalives_idle=10,
                             keepalives_interval=3, keepalives_count=2, tcp_user_timeout=5000)
            try:
                yield db
            except (DirectoryUnavailable, LockNotAvailable, QueryCanceled):
                # The directory transaction rolls back before returning its lease.
                if not db.closed and db.info.transaction_status == TransactionStatus.IDLE:
                    returned = (identity, db, monotonic())
                raise
            else:
                returned = (identity, db, monotonic())
        except OperationalError as exc:
            raise DirectoryUnavailable(503, "项目邀请目录暂不可达", headers={"Retry-After": "2"}) from exc
        finally:
            with self.return_lock:
                if not self.closing.is_set():
                    self.slots.put_nowait(returned)
                if (self.closing.is_set() or returned is None) and db is not None:
                    db.close()

    def close(self):
        with self.return_lock:
            self.closing.set()
            while True:
                try:
                    session = self.slots.get_nowait()
                except Empty:
                    break
                if session is not None:
                    session[1].close()


@contextmanager
def active_directory(credential):
    from psycopg import OperationalError
    from psycopg.errors import LockNotAvailable, QueryCanceled

    if isinstance(credential, DirectoryConnections):
        session = credential.connection()
    elif isinstance(credential, (str, os.PathLike)):
        session = connect(credential)
    else:
        session = nullcontext(credential)
    try:
        with session as db, db.transaction():
            db.execute("SET LOCAL statement_timeout = '2s'")
            db.execute("SET LOCAL lock_timeout = '1s'")
            state = db.execute("SELECT state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
            if state != ("ACTIVE",):
                raise DirectoryMaintenance()
            yield db
    except (OperationalError, LockNotAvailable, QueryCanceled) as exc:
        raise DirectoryUnavailable(503, "项目邀请目录暂不可达", headers={"Retry-After": "2"}) from exc


def membership(credential, issuer, subject, email):
    with active_directory(credential) as db:
        rows = db.execute(
            "SELECT account_id,project_id FROM resolve_workbench_invite(%s,%s,%s)", (issuer, subject, email)
        ).fetchall()
    return (rows[0][0] if rows else None), {project for _, project in rows}


def project_access(credential, issuer, subject, email):
    from psycopg.errors import UndefinedFunction

    try:
        with active_directory(credential) as db:
            rows = db.execute(
                "SELECT account_id,project_id,access_mode FROM resolve_workbench_access(%s,%s,%s)",
                (issuer, subject, email),
            ).fetchall()
    except UndefinedFunction:
        # The legacy resolver returns ordinary members only after either migration.
        account, projects = membership(credential, issuer, subject, email)
        return account, dict.fromkeys(projects, "member")
    return (rows[0][0] if rows else None), {project: mode for _, project, mode in rows}


def audit(credential, actor_hash, account, project, method, operation, status, request_id=None):
    with active_directory(credential) as db:
        if request_id is not None:
            bound = db.execute(
                """SELECT set_config('sim_platform.workbench_request_id',%s,true) FROM pg_catalog.pg_index
                   WHERE indexrelid=to_regclass('sim_platform.workbench_access_request_phase') AND indisvalid""",
                (str(request_id),),
            ).fetchone()
            if bound is None:
                raise DirectoryUnavailable(503, "项目邀请目录待升级，写操作尚未开放")
        db.execute(
            """INSERT INTO workbench_access_events(subject_sha256,account_id,project_id,method,operation,status)
                      VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (actor_hash, account, project, method, operation, status),
        )


def _import_trial_scope(db, account, project):
    return db.execute("SELECT deadline,import_id FROM workbench_import_trial_scope(%s,%s)", (account, project)).fetchone()


def import_trial_scope(credential, account, project):
    with active_directory(credential) as db:
        return _import_trial_scope(db, account, project)


def admit_import_trial(credential, account, issuer, subject, email, project, deadline, key_sha, archive_sha):
    with active_directory(credential) as db:
        decision, request_id = db.execute(
            "SELECT decision,request_id FROM admit_workbench_import_trial(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (account, issuer, subject, email, project, deadline, key_sha, archive_sha, uuid4()),
        ).fetchone()
        # Keep the scope lookup inside the admission transaction while its grant row is locked.
        scope = _import_trial_scope(db, account, project) if decision == "different" else None
        return decision, request_id, scope[1] if scope else None


async def body(request, limit):
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "请求长度无效")
        if int(length) > limit:
            raise HTTPException(413, "上传超过项目单次字节额度")
    staged = tempfile.SpooledTemporaryFile(max_size=min(limit, 1024**2))
    total = 0
    try:
        async for piece in request.stream():
            total += len(piece)
            if total > limit:
                raise HTTPException(413, "上传超过项目单次字节额度")
            if piece:
                await run_in_threadpool(staged.write, piece)
        if length is not None and total != int(length):
            raise HTTPException(400, "请求内容不完整")
        staged.seek(0)
        return staged, total
    except BaseException:
        staged.close()
        raise


async def chunks(stream):
    while piece := await run_in_threadpool(stream.read, 256 * 1024):
        yield piece


def create_gateway(configuration):
    issuer, credential, projects, configured_routes, capacity = settings(configuration)
    routes_by_host = {host: [r for r in configured_routes if project.public_registration or not r.registration_only]
                      for host, project in projects.items()}

    def import_status_location(import_id, routes):
        if import_id:
            location = IMPORT_STATUS_PREFIX + import_id
            if any("GET" in route.methods and route.pattern.fullmatch(location) for route in routes):
                return location
        return None

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=httpx.Timeout(120, connect=5)
        ) as http:
            app.state.http = http
            sessions = DirectoryConnections(credential, capacity)
            app.state.directory = sessions
            app.state.pending_writes = asyncio.BoundedSemaphore(capacity)
            try:
                yield
            finally:
                await run_in_threadpool(sessions.close)
                app.state.directory = credential

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.directory = credential

    @app.get("/signed-out")
    def signed_out(request: Request):
        project = projects.get(request.headers.get("host", "").lower())
        if project and project.public_registration:
            return registration.signed_out_page()
        if project and project.session_only_landing:
            return login_page()
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>已退出</title>'
            '<h1>已退出工作台</h1><a href="/oauth2/start?rd=%2F">使用受邀账号登录</a></html>',
            headers={"Cache-Control": "no-store"},
        )

    @app.api_route("/{path:path}", methods=sorted(METHODS))
    async def workbench(path, request: Request):
        # Uvicorn supplies no TCP peer for a Unix socket. The CLI below never binds a TCP port.
        if request.scope.get("client") is not None:
            raise HTTPException(403, "项目入口需要经过专属身份代理")
        host = request.headers.get("host", "").lower()
        project = projects.get(host)
        if project is None:
            raise HTTPException(404, "项目入口不存在")
        routes = routes_by_host[host]
        subjects = request.headers.getlist("x-forwarded-user")
        emails = request.headers.getlist("x-forwarded-email")
        if len(subjects) != 1 or len(emails) != 1 or not subjects[0] or not emails[0]:
            raise HTTPException(401, "需要邀请登录")
        subject, email = subjects[0], emails[0]
        actor_hash = sha256((issuer + "\0" + subject).encode()).hexdigest()
        directory = app.state.directory
        account, member_of = await run_in_threadpool(project_access, directory, issuer, subject, email)
        mode = member_of.get(project.id)
        if mode == IMPORT_TRIAL and not project.allow_import_trial:
            mode = "session_only"
        method = request.method
        receipt = None

        async def record(operation, code):
            args = (directory, actor_hash, account, project.id, method, operation, code, receipt)
            try:
                await run_in_threadpool(audit, *args)
            except DirectoryMaintenance:
                raise
            except DirectoryUnavailable:
                if receipt is None or code == 102:
                    raise
                # Only the audit is retried. Its terminal event is unique even after a lost commit reply.
                await run_in_threadpool(audit, *args)

        site_owner = False
        if project.public_registration:
            open_directory = partial(active_directory, directory)
            site_owner, state = await run_in_threadpool(registration.status, open_directory, issuer, subject, project.id)
            if site_owner:
                mode = "member"
            handled = await registration.handle(path, request, open_directory, (issuer, subject, email), project,
                                                site_owner, state, mode, record)
            if handled is not None:
                return handled
            if path == "api/auth/logout" and method == "POST" and request.headers.getlist("origin") == [project.origin]:
                await record("logout", 303 if "text/html" in request.headers.get("accept", "") else 200)
                target = "/oauth2/sign_out?rd=%2Fsigned-out"
                if "text/html" in request.headers.get("accept", ""):
                    return RedirectResponse(target, status_code=303, headers=registration.PRIVATE)
                return JSONResponse({"authenticated": False, "redirect": target}, headers=registration.PRIVATE)
            if not mode and not path and method == "GET":
                return RedirectResponse("/access", status_code=303, headers=registration.PRIVATE)
        if mode not in {"member", "session_only", TRIAL_MODE, IMPORT_TRIAL}:
            await record("project-access", 403)
            if method == "GET" and not path:
                choices = " ".join(
                    f'<a href="{escape(p.origin, quote=True)}">{escape(p.name)}</a>'
                    for p in projects.values()
                    if member_of.get(p.id) in {"member", TRIAL_MODE}
                    or (member_of.get(p.id) == IMPORT_TRIAL and p.allow_import_trial)
                )
                return HTMLResponse(
                    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                    "<title>项目访问受限</title><h1>当前邀请没有该项目的访问权限</h1>" + choices + "</html>",
                    status_code=403,
                    headers={"Cache-Control": "no-store"},
                )
            raise HTTPException(403, "当前邀请没有该项目的访问权限")
        if method not in {"GET", "HEAD"} and request.headers.get("origin") != project.origin:
            await record("origin-check", 403)
            raise HTTPException(403, "请从本项目的 HTTPS 工作台提交操作")
        browser_landing = (
            project.session_only_landing
            and request.headers.get("sec-fetch-mode", "navigate") == "navigate"
            and request.headers.get("accept", "").partition(",")[0].strip().lower() == "text/html"
        )
        browser_session = mode == "session_only" and browser_landing
        if path == "api/auth/session" and method == "GET":
            if mode == "session_only":
                await record("session-only-session", 200)
                if browser_session:
                    return session_page(project.name)
            if mode in {"member", TRIAL_MODE, IMPORT_TRIAL} and browser_landing:
                return RedirectResponse("/", status_code=303, headers={"Cache-Control": "private, no-store"})
            session = {
                "authenticated": True,
                "mode": "oidc",
                **({"access_mode": mode} if mode != "member" else {}),
                "project": project.id,
                "can_register_resources": mode == "member" and any(
                    "POST" in r.methods and r.pattern.fullmatch("/api/resources") for r in routes),
                **({"site_owner": site_owner, "project_registration": True} if project.public_registration else {}),
                "projects": [
                    {"id": p.id, "name": p.name, "origin": p.origin} for p in projects.values()
                    if p.id == project.id or (mode == "member" and member_of.get(p.id) == "member")
                    or (site_owner and p.public_registration)
                ],
            }
            if mode == IMPORT_TRIAL:
                trial = await run_in_threadpool(import_trial_scope, directory, account, project.id)
                location = import_status_location(trial[1], routes) if trial else None
                if location:
                    session["trial_import_status_url"] = location
            return JSONResponse(session, headers={"Cache-Control": "private, no-store", "Vary": "Accept, Sec-Fetch-Mode"})
        if path == "api/auth/logout" and method == "POST":
            await record("logout", 303 if browser_session else 200)
            target = "/oauth2/sign_out?rd=%2Fsigned-out"
            if browser_session:
                return RedirectResponse(target, status_code=303, headers={"Cache-Control": "private, no-store"})
            return {"authenticated": False, "redirect": target}
        if mode == "session_only":
            await record("session-only-denied", 403)
            raise HTTPException(403, "当前项目成员仅可检查登录会话和退出")
        path = "/" + path
        if (
            not re.fullmatch(r"/[a-zA-Z0-9_./:-]*", path)
            or "//" in path
            or any(part in {".", ".."} for part in path.split("/"))
            or request.scope["raw_path"] != path.encode()
        ):
            await record("route-check", 404)
            raise HTTPException(404, "资源路径不可用")
        read = method in {"GET", "HEAD"}
        web = read and (path == "/" or path.startswith("/assets/") or path == "/favicon.ico")
        if mode == TRIAL_MODE and not (read and (web or path in TRIAL_READ_PATHS)):
            await record("trial-read-only-denied", 403)
            raise HTTPException(403, "试用期间只能查看项目概览和运行记录")
        trial_upload = mode == IMPORT_TRIAL and method == "POST" and path == DATASET_IMPORT_PATH
        if mode == IMPORT_TRIAL and not (trial_upload or (read and (web or IMPORT_TRIAL_READ_PATH.fullmatch(path)))):
            await record("trial-import-denied", 403)
            raise HTTPException(403, "当前试用只允许导入一份小型示范 ZIP 及相关读取")
        if web:
            operation = "web"
        else:
            matched = next((r for r in routes if method in r.methods and r.pattern.fullmatch(path)), None)
            if not matched or not path.startswith("/api/") or path.startswith("/api/auth/"):
                await record("route-disabled", 403)
                raise HTTPException(403, "该功能尚未为受邀项目开放")
            operation = matched.name
        trial = None
        if mode == IMPORT_TRIAL and (trial_upload or path.startswith(IMPORT_STATUS_PREFIX)):
            trial = await run_in_threadpool(import_trial_scope, directory, account, project.id)
            if trial is None or (not trial_upload and path != IMPORT_STATUS_PREFIX + (trial[1] or "")):
                await record("trial-import-denied", 403)
                raise HTTPException(403, "当前试用没有这条导入回执")
        headers = {k: v for k, v in request.headers.items() if k in REQUEST_HEADERS}
        if method == "POST" and request.headers.get("prefer", "").strip().lower() == "respond-async":
            headers["prefer"] = "respond-async"
        headers["accept-encoding"] = "identity"
        headers["authorization"] = "Bearer " + project.token
        headers["x-sim-expected-authority"] = project.authority_id
        trial_location = None
        if trial_upload:
            key = headers.get("idempotency-key", "")
            if not key.isascii() or not 1 <= len(key) <= 128 or headers.get("prefer") != "respond-async":
                await record("trial-import-denied", 400)
                raise HTTPException(400, "请使用工作台的异步导入及原幂等键")
            if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/zip":
                await record("trial-import-denied", 415)
                raise HTTPException(415, "请上传一份示范 ZIP")
            key_sha = sha256(key.encode()).hexdigest()
            trial_location = import_status_location("import-" + key_sha, routes)
            if not trial_location:
                await record("trial-import-denied", 403)
                raise HTTPException(403, "当前试用未配置导入结果读取")
            operation = "trial-dataset-import"
        url = httpx.URL(project.upstream + path).copy_with(query=request.scope["query_string"] or None)
        staged = None
        response = None
        upstream_status = None
        receipt_location = None
        permit = False
        handed_off = False
        forwarding_write = False
        replayed_receipt = None
        try:
            if not read:
                limit = min(project.max_upload, IMPORT_TRIAL_BYTES) if trial_upload else project.max_upload
                staged, length = await body(request, limit)
                if trial_upload and not length:
                    raise HTTPException(400, "请选择一份非空示范 ZIP")
                headers["content-length"] = str(length)
                try:
                    await asyncio.wait_for(app.state.pending_writes.acquire(), timeout=2)
                except asyncio.TimeoutError:
                    raise DirectoryUnavailable(503, "项目写请求繁忙，请稍后重试", headers={"Retry-After": "2"}) from None
                permit = True
                if trial_upload:
                    archive_sha = sha256(await run_in_threadpool(staged.read)).hexdigest()
                    staged.seek(0)
                    decision, request_id, original_import_id = await run_in_threadpool(
                        admit_import_trial, directory, account, issuer, subject, email, project.id, trial[0], key_sha, archive_sha
                    )
                    if decision == "different":
                        await record(operation, 409)
                        location = import_status_location(original_import_id, routes)
                        content = {"detail": "本次试用已有一次导入提交，请读取原导入状态。"}
                        exposed = {"cache-control": "private, no-store"}
                        if location:
                            content["import_id"] = original_import_id
                            exposed["location"] = location
                        return JSONResponse(content, status_code=409, headers=exposed)
                    if decision == "replay":
                        replayed_receipt = request_id
                        operation = "trial-import-readback"
                    elif decision == "admitted":
                        receipt = request_id
                    else:
                        raise HTTPException(403, "导入试用已到期或已撤回")
                else:
                    receipt = uuid4()
                    await record(operation, 102)
            if replayed_receipt is None:
                outgoing = httpx.Request(method, url, headers=headers, content=chunks(staged) if staged else None)
            else:
                lookup_headers = {k: headers[k] for k in ("authorization", "x-sim-expected-authority", "accept-encoding")}
                outgoing = httpx.Request("GET", project.upstream + trial_location, headers=lookup_headers)
            http = request.app.state.http
            forwarding_write = receipt is not None
            response = await http.send(outgoing, stream=True)
            if operation != "web" and response.headers.get("x-sim-authority-id") != project.authority_id:
                raise HTTPException(503, "项目上游身份待复核")
            if replayed_receipt is not None:
                if response.status_code != 200:
                    await record(operation, response.status_code)
                    return uncertain_write(replayed_receipt, upstream_status=response.status_code, location=trial_location)
                receipt_location = trial_location
            if forwarding_write and (
                response.is_redirect or (trial_upload and response.is_success and
                    (response.status_code not in {200, 202} or response.headers.get("location") != trial_location))
            ):
                upstream_status = response.status_code
                await record(operation, upstream_status)
                return uncertain_write(receipt, upstream_status=upstream_status, location=trial_location)
            if response.is_redirect:
                target = urlsplit(response.headers.get("location", ""))
                if (
                    not project.object_origin
                    or method not in {"GET", "HEAD"}
                    or not target.path.startswith("/")
                    or target.username
                    or target.password
                    or target.fragment
                    or target.scheme + "://" + target.netloc != project.object_origin
                ):
                    raise HTTPException(502, "下载目标与当前项目的对象存储不一致")
                await response.aclose()
                download_headers = {k: v for k, v in headers.items() if k in {"range", "if-range", "accept-encoding"}}
                response = await http.send(
                    httpx.Request(method, target.geturl(), headers=download_headers), stream=True
                )
                if response.is_redirect:
                    raise HTTPException(502, "固定对象版本下载未完成")
            upstream_status = response.status_code
            location = response.headers.get("location", "")
            if trial_upload and forwarding_write:
                receipt_location = trial_location
            elif (response.status_code in {200, 202} and location.startswith("/api/")
                  and any("GET" in r.methods and r.pattern.fullmatch(location) for r in routes)):
                receipt_location = location
            await record(operation, response.status_code)
            exposed = {k: v for k, v in response.headers.items() if k in RESPONSE_HEADERS}
            if receipt_location:
                exposed["location"] = receipt_location
            exposed["cache-control"] = "private, no-store"
            if receipt is not None or replayed_receipt is not None:
                exposed["x-workbench-request-id"] = str(receipt or replayed_receipt)
            downstream = StreamingResponse(
                response.aiter_raw(),
                status_code=response.status_code,
                headers=exposed,
                background=BackgroundTask(response.aclose),
            )
            handed_off = True
            return downstream
        except DirectoryUnavailable:
            if forwarding_write or replayed_receipt is not None:
                return uncertain_write(receipt or replayed_receipt, upstream_status=upstream_status,
                                       location=trial_location or receipt_location)
            raise
        except (HTTPException, httpx.HTTPError) as exc:
            if trial_upload and (forwarding_write or replayed_receipt is not None):
                try:
                    await record(operation, 503)
                except DirectoryUnavailable:
                    pass
                detail = None
                if forwarding_write and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                    detail = "连接项目服务失败，本次试用的导入回执已记录。"
                return uncertain_write(receipt or replayed_receipt, location=trial_location, detail=detail)
            if forwarding_write:
                connected = not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                try:
                    await record(operation, 503)
                    recorded = True
                except DirectoryUnavailable:
                    recorded = False
                if connected:
                    return uncertain_write(receipt)
                reply_headers = {"x-workbench-request-id": str(receipt), "cache-control": "private, no-store"}
                detail = "写请求未发送，审计回执待确认，请按编号核对"
                if recorded:
                    detail = "写请求未发送，可稍后使用原请求重试"
                    reply_headers["retry-after"] = "2"
                return JSONResponse({"detail": detail, "request_id": str(receipt)}, status_code=503, headers=reply_headers)
            if isinstance(exc, HTTPException):
                await record(operation, exc.status_code)
                raise
            await record(operation, 503)
            if method == "GET" and path == "/" and "text/html" in request.headers.get("accept", ""):
                if isinstance(exc, httpx.TransportError):
                    return workbench_reconnecting()
            return JSONResponse({"detail": "项目服务暂时无法连接"}, status_code=503)
        finally:
            try:
                if response is not None and not handed_off:
                    await response.aclose()
            finally:
                if permit:
                    app.state.pending_writes.release()
                if staged is not None:
                    staged.close()

    return app


def main():
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--socket", type=Path, required=True)
    args = parser.parse_args()
    directory = args.socket.parent
    if (
        directory.resolve(strict=True) != directory
        or directory.stat().st_mode & 0o077
        or directory.stat().st_uid != os.getuid()
    ):
        parser.error("The gateway socket requires a private directory owned by this service")
    uvicorn.run(create_gateway(args.config), uds=str(args.socket), proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
