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
            with pytest.raises(gateway.DirectoryUnavailable) as busy:
                executor.submit(get_pid).result(timeout=5)
            assert busy.value.status_code == 503 and busy.value.headers["Retry-After"] == "2"
        assert get_pid() == pid
        held.close()
        assert get_pid() != pid
    finally:
        sessions.close()


def test_gateway_reuses_directory_sessions_and_rechecks_every_grant(postgres_credentials, tmp_path, monkeypatch):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    owner = postgres_credentials[0]
    activate(owner, empty=True)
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
