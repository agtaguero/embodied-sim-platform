"""Verify connection reuse without caching invitation or authority decisions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from local_platform.identity import gateway
from local_platform.identity.directory import grant_gateway, invite
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect


def test_directory_capacity_returns_a_retryable_response_and_recovers(postgres_credentials):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    sessions = gateway.DirectoryConnections(owner, 1)

    def get_pid():
        with gateway.active_directory(sessions) as db:
            return db.info.backend_pid

    try:
        with ThreadPoolExecutor(max_workers=1) as executor, gateway.active_directory(sessions) as held:
            pid = held.info.backend_pid
            assert held.execute("SHOW lock_timeout").fetchone() == ("1s",)
            assert held.execute("SHOW statement_timeout").fetchone() == ("2s",)
            with pytest.raises(gateway.DirectoryUnavailable) as busy:
                executor.submit(get_pid).result(timeout=5)
            assert busy.value.status_code == 503 and busy.value.headers["Retry-After"] == "2"
        assert get_pid() == pid
        held.close()
        assert get_pid() != pid
    finally:
        sessions.close()


def test_idle_directory_session_expires_and_shutdown_leaves_borrower_in_charge(postgres_credentials, monkeypatch):
    owner = postgres_credentials[0]
    clock = [100.0]
    monkeypatch.setattr(gateway, "monotonic", lambda: clock[0])
    sessions = gateway.DirectoryConnections(owner, 1)
    with sessions.connection() as first:
        pid = first.info.backend_pid
        options = first.info.get_parameters()
        assert options["tcp_user_timeout"] == "5000" and options["connect_timeout"] == "5"
    with sessions.connection() as reused:
        assert reused.info.backend_pid == pid
    clock[0] += 61
    with ThreadPoolExecutor(max_workers=1) as pool:
        with sessions.connection() as active:
            assert first.closed and active.info.backend_pid != pid
            stopped = pool.submit(sessions.close)
            stopped.result(timeout=1)
            assert active.execute("SELECT 1").fetchone() == (1,)
            with pytest.raises(gateway.DirectoryMaintenance):
                with sessions.connection():
                    pytest.fail("closing directory admitted a caller")
    assert active.closed


def test_directory_read_returns_during_a_maintenance_lock_and_recovers(postgres_credentials):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    sessions = gateway.DirectoryConnections(owner, 1)
    try:
        with gateway.active_directory(sessions) as ready:
            original_pid = ready.info.backend_pid
        with connect(owner) as admin, admin.transaction():
            admin.execute("SELECT state FROM domain_authority WHERE singleton FOR UPDATE")
            with pytest.raises(gateway.DirectoryUnavailable) as pending:
                with gateway.active_directory(sessions):
                    pytest.fail("crossed the maintenance fence")
            assert pending.value.status_code == 503 and pending.value.headers["Retry-After"] == "2"
        with gateway.active_directory(sessions) as available:
            assert available.execute("SELECT 1").fetchone() == (1,)
            assert available.info.backend_pid == original_pid
        with connect(owner) as admin:
            admin.execute("UPDATE domain_authority SET state='FROZEN'")
            with pytest.raises(gateway.DirectoryMaintenance):
                with gateway.active_directory(sessions):
                    pytest.fail("read from a frozen authority")
            admin.execute("UPDATE domain_authority SET state='ACTIVE'")
        with gateway.active_directory(sessions) as resumed:
            assert resumed.info.backend_pid == original_pid
    finally:
        sessions.close()


def test_audit_intent_requires_the_upgraded_directory_and_preserves_earlier_events(empty_postgres_target, monkeypatch):
    from local_platform.persistence import postgres

    owner = empty_postgres_target
    versions = postgres._versions()
    with monkeypatch.context() as patch:
        patch.setattr(postgres, "_versions", lambda scope: versions[:21])
        assert postgres.migrate(owner) == 21
        activate(owner, empty=True)
    fields = (owner, "a" * 64, None, "test", "POST", "dataset-import")
    gateway.audit(*fields, 200)
    receipt = uuid4()
    with pytest.raises(gateway.DirectoryUnavailable, match="待升级"):
        gateway.audit(*fields, 102, receipt)
    assert postgres.migrate(owner) >= 22
    gateway.audit(*fields, 102, receipt)
    gateway.audit(*fields, 202, receipt)
    with connect(owner) as db:
        assert db.execute("SELECT status,request_id FROM workbench_access_events ORDER BY id").fetchall() == [
            (200, None), (102, receipt), (202, receipt)]


@pytest.mark.parametrize("fault", [
    "lost-commit-reply", "audit-offline", "maintenance", "read-timeout", "wrong-authority",
    "connect-error", "connect-timeout", "pool-timeout", "write-timeout", "trusted-redirect", "untrusted-redirect",
])
def test_mutation_reserves_its_audit_before_forwarding(active_invitation, tmp_path, monkeypatch, fault):
    owner = active_invitation
    issuer, origin = "https://issuer.test/oidc", "https://a.workstation.test"
    invite(owner, issuer, "member@example.test", ["team-a"])
    token = tmp_path / "token"
    token.write_text(uuid4().hex)
    config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_bytes())
    authority = str(uuid4())
    project = dict(config["projects"][0], origin=origin, authority_id=authority, token_file=str(token))
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(dict(config, issuer=issuer, projects=[project], directory_max_connections=1,
                                    directory_credential_file=str(owner))))
    app = gateway.create_gateway(path)
    received = []
    terminal_writes = []
    persist = gateway.audit
    location = "/api/dataset-imports/import-" + "a" * 32

    def lost_commit_reply(*args):
        if args[-2] == 202:
            terminal_writes.append(args[-1])
            if fault == "audit-offline":
                raise gateway.DirectoryUnavailable(503, "合成审计断开", headers={"Retry-After": "2"})
        persist(*args)
        if args[-2] == 202:
            if len(terminal_writes) == 1:
                raise gateway.DirectoryUnavailable(503, "合成审计提交回执丢失")
    monkeypatch.setattr(gateway, "audit", lost_commit_reply)

    write_headers = {} if fault in {"read-timeout", "wrong-authority"} else {"Idempotency-Key": "one"}
    pre_send = {"connect-error": httpx.ConnectError, "connect-timeout": httpx.ConnectTimeout, "pool-timeout": httpx.PoolTimeout}

    async def submit():
        reached, release = asyncio.Event(), asyncio.Event()

        async def upstream(request):
            reached.set()
            await asyncio.wait_for(release.wait(), timeout=8)
            if fault in pre_send:
                raise pre_send[fault]("synthetic failure before sending", request=request)
            received.append(request.headers.get("Idempotency-Key"))
            if fault == "read-timeout":
                raise httpx.ReadTimeout("synthetic upstream accepted the write but lost its reply", request=request)
            if fault == "write-timeout":
                raise httpx.WriteTimeout("transmission interrupted", request=request)
            if fault == "maintenance":
                with connect(owner) as admin:
                    admin.execute("UPDATE domain_authority SET state='FROZEN'")
            response_authority = str(uuid4()) if fault in {"wrong-authority", "untrusted-redirect"} else authority
            if fault in {"trusted-redirect", "untrusted-redirect"}:
                return httpx.Response(303, headers={"X-Sim-Authority-ID": response_authority, "Location": "/fixture-target"})
            return httpx.Response(202, headers={"X-Sim-Authority-ID": response_authority, "Location": location},
                                  stream=httpx.ByteStream(b'{"id":"accepted-once"}'))

        headers = {"x-forwarded-user": "member", "x-forwarded-email": "member@example.test", "origin": origin}
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as peer:
            app.state.http = peer
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None),
                                         base_url=origin, headers=headers) as client:
                route = "/api/datasets/import"
                first = asyncio.create_task(client.post(route, content=b"fixture", headers=write_headers))
                try:
                    await asyncio.wait_for(reached.wait(), timeout=4)
                    assert app.state.directory.slots.qsize() == 1
                    assert (await client.get("/api/auth/session")).status_code == 200
                    with connect(owner) as observer:
                        pending = observer.execute("SELECT request_id,status FROM workbench_access_events").fetchone()
                        assert pending[0] is not None and pending[1] == 102
                    # Only our idle test gateway connection is closed. The pending business write retains its permit.
                    with app.state.directory.connection() as idle:
                        idle.close()
                    rejected = await client.post(route, content=b"fixture", headers={"Idempotency-Key": "two"})
                    assert rejected.status_code == 503 and rejected.headers["Retry-After"] == "2"
                finally:
                    release.set()
                    accepted = await first
                if fault == "lost-commit-reply":
                    assert accepted.status_code == 202 and accepted.json()["id"] == "accepted-once"
                else:
                    assert accepted.status_code == 503
                    assert accepted.json()["request_id"] == str(pending[0])
                    if fault in pre_send:
                        assert accepted.headers.get("Retry-After") == "2" and "未发送" in accepted.json()["detail"]
                    else:
                        assert "retry-after" not in accepted.headers and "先读回" in accepted.json()["detail"]
                assert accepted.headers["x-workbench-request-id"] == str(pending[0])
                if fault == "trusted-redirect":
                    assert accepted.json()["upstream_status"] == 303 and "location" not in accepted.headers
                    assert "fixture-target" not in accepted.text
                elif fault in {*pre_send, "read-timeout", "write-timeout", "wrong-authority", "untrusted-redirect"}:
                    assert "location" not in accepted.headers and "upstream_status" not in accepted.json()
                else:
                    assert accepted.headers["Location"] == location
                    if fault != "lost-commit-reply":
                        assert accepted.json()["upstream_status"] == 202

    asyncio.run(submit())
    assert received == ([] if fault in pre_send else [write_headers.get("Idempotency-Key")])
    if fault in {"lost-commit-reply", "audit-offline"}:
        assert len(terminal_writes) == 2 and terminal_writes[0] == terminal_writes[1]
    with connect(owner) as db:
        events = db.execute("SELECT operation,status,request_id FROM workbench_access_events ORDER BY id").fetchall()
        statuses = [102]
        if fault in {*pre_send, "read-timeout", "write-timeout", "wrong-authority", "untrusted-redirect"}:
            statuses.append(503)
        elif fault in {"lost-commit-reply", "trusted-redirect"}:
            statuses.append(303 if fault == "trusted-redirect" else 202)
        assert events == [("dataset-import", status, events[0][2]) for status in statuses]


def test_gateway_reuses_directory_sessions_and_rechecks_every_grant(active_invitation, tmp_path, monkeypatch):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    owner = active_invitation
    issuer, origin = "https://issuer.test/oidc", "https://a.workstation.test"
    role = "gateway_test_" + uuid4().hex
    account = invite(owner, issuer, "member@example.test", ["team-a"])
    credential = tmp_path / "directory"
    credential.write_text(make_conninfo(owner.read_text().strip(), options="-c role=" + role))
    token = tmp_path / "service-token"
    token.write_text(uuid4().hex)
    template = Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json"
    config = json.loads(template.read_bytes())
    project = dict(config["projects"][0], origin=origin, upstream="http://127.0.0.1:1",
                   authority_id=str(uuid4()), token_file=str(token))
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(dict(config, issuer=issuer, projects=[project], directory_max_connections=1,
                                    directory_credential_file=str(credential))))
    opened = []

    def counted(path, **options):
        db = connect(path, **options)
        opened.append(db)
        return db

    monkeypatch.setattr(gateway, "connect", counted)
    app = gateway.create_gateway(path)
    headers = {"x-forwarded-user": "member", "x-forwarded-email": "member@example.test", "origin": origin}
    with connect(owner) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        try:
            grant_gateway(owner, role)

            async def requests():
                async with app.router.lifespan_context(app):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None),
                                                 base_url=origin, headers=headers) as client:
                        assert (await client.get("/api/auth/session")).status_code == 200
                        assert (await client.post("/api/auth/logout")).status_code == 200
                        admin.execute("UPDATE invited_accounts SET active=false WHERE id=%s", (account,))
                        assert (await client.get("/api/auth/session")).status_code == 403
                        assert len(opened) == 1
                        replacement = tmp_path / "rotated-directory"
                        replacement.write_bytes(credential.read_bytes())
                        replacement.replace(credential)
                        assert (await client.get("/api/auth/session")).status_code == 403
                        assert len(opened) == 2 and opened[0].closed
                        admin.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
                        response = await client.get("/api/auth/session")
                        assert response.status_code == 503 and response.headers["Retry-After"]

            asyncio.run(requests())
            assert all(db.closed for db in opened)
            assert admin.execute("SELECT operation,status FROM workbench_access_events ORDER BY id").fetchall() == [
                ("logout", 200), ("project-access", 403), ("project-access", 403)
            ]
        finally:
            name = sql.Identifier(role)
            admin.execute(sql.SQL("DROP OWNED BY {}").format(name))
            admin.execute(sql.SQL("DROP ROLE {}").format(name))
