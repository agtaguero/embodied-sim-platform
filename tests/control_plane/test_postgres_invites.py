"""Real SQL invite binding, scoped audit, concurrent byte reservations and authority fencing."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_artifacts as artifacts
from tests.control_plane import test_postgres_split as split

base_rig = artifacts.base_rig
api_db = artifacts.api_db
controllers = artifacts.controllers
objects = artifacts.objects


def test_verified_subject_is_pinned_and_each_request_obeys_current_membership(postgres_credentials, tmp_path):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from psycopg.errors import InsufficientPrivilege
    from fastapi import HTTPException
    from local_platform.identity.directory import grant_gateway, invite
    from local_platform.identity.gateway import audit, membership

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    role, issuer = "invite_" + uuid4().hex, "https://issuer.test/oidc"
    path = tmp_path / "invite-reader"
    path.write_text(make_conninfo(owner.read_text().strip(), options="-c role=" + role))
    path.chmod(0o600)
    with connect(owner) as db:
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            grant_gateway(owner, role)
            a = invite(owner, issuer, "A@example.test", ["team-a", "team-b"])
            b = invite(owner, issuer, "B@example.test", ["team-b"])
            with ThreadPoolExecutor(max_workers=4) as pool:
                repeated = list(pool.map(lambda _: membership(path, issuer, "sub-a", "a@example.test"), range(4)))
            assert all(item == (a, {"team-a", "team-b"}) for item in repeated)
            assert membership(path, issuer, "sub-b", "b@example.test") == (b, {"team-b"})
            assert membership(path, issuer, "different-subject", "a@example.test") == (None, set())
            assert membership(path, "https://other.test/oidc", "sub-a", "a@example.test") == (None, set())
            db.execute("UPDATE invited_accounts SET active=false WHERE id=%s", (a,))
            assert membership(path, issuer, "sub-a", "a@example.test") == (None, set())
            assert membership(path, issuer, "sub-a", "new@example.test") == (None, set())
            new_account = invite(owner, issuer, "new@example.test", ["team-new"])
            with ThreadPoolExecutor(max_workers=3) as pool:
                rebound = list(pool.map(lambda _: membership(path, issuer, "sub-a", "new@example.test"), range(3)))
            assert all(result == (new_account, {"team-new"}) for result in rebound)
            assert new_account != a
            assert db.execute("SELECT active,subject FROM invited_accounts WHERE id=%s", (a,)).fetchone() == (False,"sub-a")
            assert membership(path, issuer, "unrelated", "new@example.test") == (None,set())
            with pytest.raises(ValueError, match="already has an active invitation"):
                invite(owner, issuer, "A@example.test", ["team-a"])
            assert membership(path, issuer, "sub-a", "new@example.test") == (new_account, {"team-new"})
            audit(path, sha256(b"subject").hexdigest(), b, "team-a", "GET", "project-access", 403)
            assert db.execute("SELECT account_id,project_id,status FROM workbench_access_events").fetchone() == (
                b,
                "team-a",
                403,
            )
            receipt = uuid4()
            for status in (102, 202, 202):
                audit(path, sha256(b"subject").hexdigest(), b, "team-b", "POST", "dataset-import", status, receipt)
            assert db.execute("SELECT status FROM workbench_access_events WHERE request_id=%s ORDER BY id",
                              (receipt,)).fetchall() == [(102,), (202,)]
            db.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
            with pytest.raises(HTTPException) as blocked:
                membership(path, issuer, "sub-b", "b@example.test")
            assert blocked.value.status_code == 503 and blocked.value.headers["Retry-After"]
            with pytest.raises(HTTPException) as blocked:
                audit(path, sha256(b"subject").hexdigest(), b, "team-b", "GET", "web", 200)
            assert blocked.value.status_code == 503
            assert db.execute("SELECT count(*) FROM workbench_access_events").fetchone() == (3,)
            with connect(path) as limited, pytest.raises(InsufficientPrivilege):
                limited.execute("UPDATE invited_accounts SET active=true WHERE id=%s", (a,))
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("allowed", [False, True])
def test_invited_session_reports_the_enrolled_resource_create_route(postgres_credentials, tmp_path, allowed):
    import asyncio
    import json
    from pathlib import Path
    import httpx
    from local_platform.identity.directory import invite
    from local_platform.identity.gateway import create_gateway

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    issuer, origin = "https://issuer.test/oidc", "https://a.workstation.test"
    invite(owner, issuer, "tester@example.test", ["team-a"])
    config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_bytes())
    token = tmp_path / "token"
    token.write_text(uuid4().hex)
    project = dict(config["projects"][0], origin=origin, upstream="http://127.0.0.1:1",
                   authority_id=str(uuid4()), token_file=str(token))
    if allowed:
        config["routes"].append({"name": "register-resource", "methods": ["POST"], "pattern": "/api/resources"})
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(dict(config, issuer=issuer, projects=[project], directory_credential_file=str(owner))))
    app = create_gateway(path)

    async def session():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None), base_url=origin) as api:
            return await api.get("/api/auth/session", headers={"x-forwarded-user": "test-subject", "x-forwarded-email": "tester@example.test"})

    reply = asyncio.run(session())
    assert reply.status_code == 200 and reply.json()["project"] == "team-a"
    assert reply.json()["can_register_resources"] is allowed


def test_web_document_reconnects_after_transport_loss_without_resubmitting_api(postgres_credentials, tmp_path):
    import asyncio
    import json
    from pathlib import Path
    import httpx
    from local_platform.identity.directory import invite
    from local_platform.identity.gateway import create_gateway

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    issuer, origin = "https://issuer.test/oidc", "https://a.workstation.test"
    invite(owner, issuer, "tester@example.test", ["team-a"])
    config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_bytes())
    token_file = tmp_path / "token"
    token_file.write_text(uuid4().hex)
    project = dict(config["projects"][0], origin=origin, upstream="http://127.0.0.1:1",
                   authority_id=str(uuid4()), token_file=str(token_file))
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(dict(config, issuer=issuer, projects=[project], directory_credential_file=str(owner))))
    app = create_gateway(path)
    calls = []

    def disconnected(request):
        calls.append((request.method, request.url.path))
        raise httpx.RemoteProtocolError("upstream closed the connection")

    async def visit():
        headers = {"x-forwarded-user": "registered-test-subject", "x-forwarded-email": "tester@example.test",
                   "accept": "text/html", "origin": origin}
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(disconnected)) as upstream:
            app.state.http = upstream
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None), base_url=origin) as api:
                page = await api.get("/", headers=headers)
                assert page.status_code == 503 and page.headers["retry-after"] == "2"
                assert "工作台正在重新连接" in page.text and 'method: "HEAD"' in page.text
                assert token_file.read_text() not in page.text
                data = await api.post("/api/datasets/import", content=b"fixture", headers=headers)
                assert data.status_code == 503
                receipt = data.json()
                assert receipt["request_id"] and receipt["request_id"] == data.headers["x-workbench-request-id"]
                assert "请先读回原操作" in receipt["detail"] and receipt["request_id"] in receipt["detail"]
                assert "retry-after" not in data.headers
                probe = await api.head("/", headers=headers)
                assert probe.status_code == 503
    asyncio.run(visit())
    assert calls == [("GET", "/"), ("POST", "/api/datasets/import"), ("HEAD", "/")]


def test_project_gateway_preserves_the_allowed_async_import_receipt(postgres_credentials, tmp_path):
    import asyncio
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    from pathlib import Path
    from threading import Thread
    import httpx
    from local_platform.identity.directory import invite
    from local_platform.identity.gateway import create_gateway

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    issuer, origin = "https://issuer.test/oidc", "https://a.workstation.test"
    invite(owner, issuer, "tester@example.test", ["team-a"])
    authority, request_id = str(uuid4()), "import-" + uuid4().hex
    location = "/api/dataset-imports/" + request_id
    observed = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            observed.append((self.path, self.headers.get("Prefer"), self.headers.get("Idempotency-Key"),
                             self.rfile.read(int(self.headers["Content-Length"]))))
            if self.path == "/api/capture-sessions":
                self.send_response(409)
                self.send_header("Idempotency-Status", "terminal")
            else:
                self.send_response(202)
                self.send_header("Location", location)
            self.send_header("X-Sim-Authority-ID", authority)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Upstream) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            token_file = tmp_path / "token"
            token_file.write_text(uuid4().hex)
            config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_text())
            config["routes"].append({"name": "capture-create", "methods": ["POST"], "pattern": "/api/capture-sessions"})
            project = dict(config["projects"][0], origin=origin, upstream="http://127.0.0.1:" + str(server.server_port),
                           authority_id=authority, token_file=str(token_file))
            path = tmp_path / "gateway.json"
            path.write_text(json.dumps(dict(config, issuer=issuer, projects=[project], directory_credential_file=str(owner))))
            app = create_gateway(path)

            async def submit(route="/api/datasets/import"):
                async with app.router.lifespan_context(app):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None, raise_app_exceptions=False), base_url=origin) as api:
                        return await api.post(route, content=b"fixture", headers={
                            "origin":origin, "x-forwarded-user":"registered-test-subject", "x-forwarded-email":"tester@example.test",
                            "prefer":"respond-async", "idempotency-key":"first-upload"})

            reply = asyncio.run(submit())
            assert reply.status_code == 202 and reply.headers["Location"] == location
            assert observed == [("/api/datasets/import", "respond-async", "first-upload", b"fixture")]
            with connect(owner) as db:
                db.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
                count = db.execute("SELECT count(*) FROM workbench_access_events").fetchone()
                paused = asyncio.run(submit())
                assert paused.status_code == 503 and paused.headers["Retry-After"]
                assert len(observed) == 1 and db.execute("SELECT count(*) FROM workbench_access_events").fetchone() == count
                db.execute("UPDATE domain_authority SET state='ACTIVE' WHERE singleton")
                assert asyncio.run(submit()).status_code == 202 and len(observed) == 2
                expired = asyncio.run(submit("/api/capture-sessions"))
                assert expired.status_code == 409 and expired.headers["Idempotency-Status"] == "terminal"
        finally:
            server.shutdown()
            thread.join(5)


def test_project_limits_fence_the_authority_and_reserve_concurrent_bytes(
    postgres_credentials, api_db, base_rig, controllers, objects, tmp_path, monkeypatch
):
    from local_platform.app.split_api import create_api
    from local_platform.cluster_execution.artifact_store.garbage import collect_garbage
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    _, config = split.split_config(base_rig, tmp_path)
    token = uuid4().hex
    for key, value in {
        "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
        "SIM_PLATFORM_AUTH_TOKEN": token,
        "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": objects[0],
        "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1",
        "SIM_PLATFORM_CLUSTER_CONFIG": config,
    }.items():
        monkeypatch.setenv(key, str(value))
    with connect(owner) as db, ExitStack() as stack:
        identity = db.execute("SELECT instance_id::text FROM domain_authority").fetchone()[0]
        api = []
        for i in range(2):
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / ("tenant-api-" + str(i))))
            api.append(
                stack.enter_context(
                    TestClient(
                        create_api(), headers={"Authorization": "Bearer " + token, "X-Sim-Expected-Authority": identity}
                    )
                )
            )

        def upload(i, key, count, expected=identity):
            return api[i].post(
                "/api/v2/artifact-uploads",
                headers={"Idempotency-Key": key, "X-Sim-Expected-Authority": expected},
                json={"schema_version": 1, "files": [artifacts.info("bytes", b"x" * count)]},
            )

        first = upload(0, "prior", 2)
        assert first.status_code == 201 and first.headers["x-sim-authority-id"] == identity
        db.execute("SELECT configure_project_object_quota('default',8,11)")
        assert upload(0, "wrong-authority", 7, str(uuid4())).status_code == 409
        assert upload(1, "too-large", 9).status_code == 413
        with ThreadPoolExecutor(max_workers=2) as pool:
            received = list(pool.map(lambda i: upload(i, "upload-" + str(i), 7), range(2)))
        assert sorted(r.status_code for r in received) == [201, 429]
        winner = next(r for r in received if r.status_code == 201)
        key = "upload-" + str(received.index(winner))
        assert upload(1, key, 7).json() == winner.json()
        assert db.execute("SELECT charged_bytes FROM project_object_quotas").fetchone() == (9,)
        uid = winner.json()["upload_id"]
        assert api[0].post("/api/v2/artifact-uploads/" + uid + "/discard").status_code == 200
        assert db.execute("SELECT charged_bytes FROM project_object_quotas").fetchone() == (9,)
        db.execute("UPDATE artifact_uploads SET expires_at=clock_timestamp()-interval '1 second' WHERE id=%s", (uid,))
        collect_garbage(ArtifactStore(controllers[0].store, objects[1]))
        assert db.execute("SELECT charged_bytes FROM project_object_quotas").fetchone() == (2,)
        assert upload(0, "next", 8).status_code == 201
