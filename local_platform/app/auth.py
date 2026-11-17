"""Built-in single-role access: one private token and HttpOnly browser sessions.

The token comes from ``SIM_PLATFORM_AUTH_TOKEN`` (deployment-injected) or a
private file in the data root created on first start. API clients send it as
``Authorization: Bearer``; the browser exchanges it once for a signed session
cookie. Kubernetes worker callbacks keep their own per-attempt bearer tokens.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import stat
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

ENVIRONMENT = "SIM_PLATFORM_AUTH_TOKEN"
TOKEN_FILE = "auth-token"
COOKIE = "sim_platform_session"
SESSION_SECONDS = 12 * 3600
MINIMUM_LENGTH = 32
PUBLIC = frozenset({("POST", "/api/auth/login"), ("GET", "/api/auth/session"), ("POST", "/api/auth/logout")})
DOCUMENTATION = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
WORKER_CALLBACK = re.compile(r"/api/cluster-execution/attempts/[^/]+/(start|heartbeat|result)\Z")
SESSION_FORMAT = re.compile(r"[0-9]{1,20}\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\Z")


def load_token(directory):
    """The deployment token, or this data root's private token (created once)."""
    value = os.environ.get(ENVIRONMENT)
    if value is not None:
        if len(value) < MINIMUM_LENGTH or any(character.isspace() for character in value):
            raise ValueError(f"{ENVIRONMENT} must be at least {MINIMUM_LENGTH} non-space characters")
        return value
    path = Path(directory) / TOKEN_FILE
    if not path.exists():
        # Publish a complete token atomically: link() never replaces an existing file,
        # so a crash or a concurrent first start cannot leave an empty or partial token.
        temporary = path.with_name(f".{TOKEN_FILE}.{secrets.token_hex(8)}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(secrets.token_urlsafe(32) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError(f"{path} must be a regular file readable only by its owner")
        value = stream.read(4096).strip()
    if len(value) < MINIMUM_LENGTH:
        raise ValueError(f"{path} does not contain a valid access token")
    return value


class Login(BaseModel):
    token: str = Field(min_length=1, max_length=4096)


class Sessions:
    def __init__(self, token):
        self.token = token
        self.key = hashlib.sha256(b"sim-platform-session\0" + token.encode()).digest()

    def _signature(self, payload):
        digest = hmac.new(self.key, payload.encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")

    def issue(self, now=None):
        expires = int((time.time() if now is None else now) + SESSION_SECONDS)
        payload = f"{expires}.{secrets.token_urlsafe(16)}"
        return payload + "." + self._signature(payload), expires

    def valid_session(self, value, now=None):
        if not isinstance(value, str) or not SESSION_FORMAT.fullmatch(value):
            return False
        expires, nonce, signature = value.split(".")
        if int(expires) <= (time.time() if now is None else now):
            return False
        return hmac.compare_digest(signature, self._signature(expires + "." + nonce))

    def valid_token(self, value):
        return isinstance(value, str) and hmac.compare_digest(value.encode(), self.token.encode())

    def authenticated(self, request):
        header = request.headers.get("authorization", "")
        if header.startswith("Bearer ") and self.valid_token(header[7:]):
            return True
        return self.valid_session(request.cookies.get(COOKIE))


def protected(method, path):
    if (method, path) in PUBLIC or method == "POST" and WORKER_CALLBACK.fullmatch(path):
        return False
    return path.startswith("/api/") or path in DOCUMENTATION


def mount_authentication(app, token):
    sessions = Sessions(token)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if protected(request.method, request.url.path) and not sessions.authenticated(request):
            return JSONResponse({"detail": "需要登录：请提供平台访问令牌"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
        return await call_next(request)

    @app.post("/api/auth/login")
    async def login(body: Login, request: Request):
        if not sessions.valid_token(body.token):
            await asyncio.sleep(0.5)  # Slow repeated guessing; the token itself is 256 bits.
            return JSONResponse({"detail": "访问令牌无效"}, status_code=401)
        value, expires = sessions.issue()
        response = JSONResponse({"authenticated": True, "expires_at": expires})
        response.set_cookie(COOKIE, value, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", path="/")
        return response

    @app.get("/api/auth/session")
    def session(request: Request):
        return {"authenticated": sessions.authenticated(request)}

    @app.post("/api/auth/logout")
    def logout():
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
        return response
    return sessions
