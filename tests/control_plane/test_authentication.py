"""Every API and schema route needs the access token or a session from it."""
import os
import stat

from fastapi.testclient import TestClient
import pytest

from local_platform.app import auth
from local_platform.app.factory import create_app
from tests.control_plane.authenticated import TEST_TOKEN, authenticated_client


@pytest.fixture
def app(tmp_path, monkeypatch):
    async def no_delay(_seconds):
        return None
    monkeypatch.setattr(auth.asyncio, "sleep", no_delay)
    return create_app(tmp_path / "data")


def test_api_and_schema_require_authentication_but_the_page_shell_does_not(app):
    with TestClient(app) as client:
        for path in ("/api/health", "/api/overview", "/api/runs", "/openapi.json", "/docs", "/api/unknown"):
            response = client.get(path)
            assert response.status_code == 401, path
            assert response.headers["www-authenticate"] == "Bearer"
        assert client.post("/api/runs", json={}).status_code == 401
        assert client.get("/").status_code in {200, 503}
        assert client.get("/api/auth/session").json() == {"authenticated": False}
        assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer " + TEST_TOKEN}).status_code == 200


def test_login_issues_an_http_only_strict_session_until_logout(app):
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"token": "wrong"}).status_code == 401
        assert "set-cookie" not in client.post("/api/auth/login", json={"token": "wrong"}).headers
        response = client.post("/api/auth/login", json={"token": TEST_TOKEN})
        assert response.status_code == 200 and response.json()["authenticated"] is True
        cookie = response.headers["set-cookie"]
        assert auth.COOKIE + "=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert "Max-Age=%d" % auth.SESSION_SECONDS in cookie and TEST_TOKEN not in cookie
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/auth/session").json() == {"authenticated": True}
        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200 and auth.COOKIE in logout.headers["set-cookie"]
        assert client.get("/api/health").status_code == 401


def test_tampered_expired_or_foreign_sessions_are_rejected(app):
    sessions = auth.Sessions(TEST_TOKEN)
    value, expires = sessions.issue(now=1000)
    assert sessions.valid_session(value, now=1001)
    assert not sessions.valid_session(value, now=expires)
    payload, signature = value.rsplit(".", 1)
    assert not sessions.valid_session(payload + "." + signature[::-1], now=1001)
    assert not sessions.valid_session(str(expires + 10**6) + value[len(str(expires)):], now=1001)
    assert not auth.Sessions("another-token-" + "1" * 32).valid_session(value, now=1001)
    for malformed in ("", "a.b", "x.y.z", "1.2.3.4", "." * 300):
        assert not sessions.valid_session(malformed, now=0)
    with TestClient(app, cookies={auth.COOKIE: sessions.issue(now=0)[0]}) as client:
        assert client.get("/api/health").status_code == 401


def test_only_worker_callbacks_bypass_user_authentication(app):
    assert not auth.protected("POST", "/api/cluster-execution/attempts/a-1/heartbeat")
    assert not auth.protected("POST", "/api/cluster-execution/attempts/a-1/result")
    assert auth.protected("GET", "/api/cluster-execution/attempts/a-1")
    assert auth.protected("POST", "/api/cluster-execution/attempts/a-1/cancel")
    assert auth.protected("POST", "/api/cluster-execution/attempts/a/1/start")
    with TestClient(app) as client:
        # No cluster backend here: the callback reaches its own handler, not the user gate.
        response = client.post("/api/cluster-execution/attempts/a-1/heartbeat", json={"fencing_token": 1, "pod_uid": "p"})
        assert response.status_code != 401
        assert client.get("/api/cluster-execution").status_code == 401


@pytest.mark.parametrize("cookie", [
    r'"9999999999.nonce.\351"',
    r'"\262.nonce.signature"',
    '9999999999.' + 'a' * 22 + '.' + 'b' * 42,
    '9' * 300 + '.' + 'a' * 22 + '.' + 'b' * 43,
])
def test_malformed_http_cookies_are_rejected_and_login_can_recover(app, cookie):
    # Exercise Starlette's quoted/octal cookie decoding, not just the validator.
    with TestClient(app) as client:
        headers = {"Cookie": auth.COOKIE + "=" + cookie}
        assert client.get("/api/health", headers=headers).status_code == 401
        session = client.get("/api/auth/session", headers=headers)
        assert session.status_code == 200 and session.json() == {"authenticated": False}
        assert client.post("/api/auth/login", headers=headers, json={"token": TEST_TOKEN}).status_code == 200
        assert client.get("/api/health").status_code == 200


def test_cross_site_writes_stay_rejected_for_authenticated_clients(app):
    with authenticated_client(app) as client:
        assert client.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403


def test_private_token_file_is_created_once_and_must_stay_private(tmp_path, monkeypatch):
    monkeypatch.delenv(auth.ENVIRONMENT)
    token = auth.load_token(tmp_path)
    path = tmp_path / auth.TOKEN_FILE
    assert len(token) >= auth.MINIMUM_LENGTH and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert auth.load_token(tmp_path) == token
    path.chmod(0o644)
    with pytest.raises(ValueError, match="readable only by its owner"):
        auth.load_token(tmp_path)
    path.unlink()
    (tmp_path / "elsewhere").write_text("x" * 64)
    os.symlink(tmp_path / "elsewhere", path)
    with pytest.raises(OSError):
        auth.load_token(tmp_path)


def test_concurrent_first_starts_share_one_complete_token(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.delenv(auth.ENVIRONMENT)
    with ThreadPoolExecutor(16) as pool:
        tokens = set(pool.map(lambda _: auth.load_token(tmp_path), range(64)))
    assert len(tokens) == 1 and len(next(iter(tokens))) >= auth.MINIMUM_LENGTH
    assert [path.name for path in tmp_path.iterdir()] == [auth.TOKEN_FILE]


@pytest.mark.parametrize("value", ["short", "x" * 31, "spaced token " + "x" * 32])
def test_deployment_token_must_be_long_and_unspaced(tmp_path, monkeypatch, value):
    monkeypatch.setenv(auth.ENVIRONMENT, value)
    with pytest.raises(ValueError, match="at least"):
        auth.load_token(tmp_path)
