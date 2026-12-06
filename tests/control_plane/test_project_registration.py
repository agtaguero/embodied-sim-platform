"""Opt-in project registration through the gateway and an independent identity database."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import CheckViolation, InsufficientPrivilege

from local_platform.identity import directory, gateway, registration
from local_platform.persistence import postgres
from tests.control_plane.test_postgres_session_only import EMAIL, ISSUER, binding_inputs
from tests.control_plane.test_postgres_import_trial import setup_gateway


@pytest.fixture
def registered_site(active_invitation, tmp_path):
    db_path = active_invitation
    proof = binding_inputs(db_path, tmp_path)
    owner = directory.bind_session_only(db_path, **proof)
    seed = dict(authority=proof["authority"], verified_callback=proof["verified_callback"])
    directory.bootstrap_site_owner(db_path, **seed)
    directory.bootstrap_site_owner(db_path, **seed)
    role = "registration_" + uuid4().hex
    limited = tmp_path / "gateway-connection"
    limited.write_text(make_conninfo(db_path.read_text(), options="-c role=" + role))
    limited.chmod(0o600)
    with postgres.connect(db_path) as db:
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            directory.grant_gateway(db_path, role, registration=True)
            yield db_path, limited, owner, seed
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_owner_bootstrap_only_keeps_the_verified_binding(registered_site):
    db_path, limited, owner, seed = registered_site
    with postgres.connect(db_path) as db:
        assert db.execute("SELECT account_id FROM workbench_site_owner").fetchall() == [(owner,)]
        assert db.execute("SELECT account_id,access_mode FROM invited_project_members").fetchall() == [(owner, "session_only")]
        proof = seed["verified_callback"]
        observed = json.loads(proof.read_text())
        proof.write_text(json.dumps(dict(observed, subject="different")))
        with pytest.raises(ValueError, match="previously verified"):
            directory.bootstrap_site_owner(db_path, **seed)
        db.execute("INSERT INTO invited_accounts(issuer,email,subject) VALUES(%s,'another@example.test','two')", (ISSUER,))
        db.execute("INSERT INTO invited_project_members(account_id,project_id) SELECT id,'team-a' FROM invited_accounts WHERE subject='two'")
        proof.write_text(json.dumps(dict(observed, subject="two", verified_email="another@example.test")))
        with pytest.raises(ValueError, match="different site owner"):
            directory.bootstrap_site_owner(db_path, **seed)
    with postgres.connect(limited) as db, pytest.raises(InsufficientPrivilege):
        db.execute("DELETE FROM workbench_site_owner")
    assert registration.status(partial(gateway.active_directory, limited), ISSUER, "two", "team-a") == (False, "new")
    assert registration.status(partial(gateway.active_directory, limited), ISSUER + "/different", "subject-one", "team-a") == (False, "new")


def test_registration_transaction_and_retries(registered_site):
    db_path, limited, owner, _ = registered_site
    open_directory = partial(gateway.active_directory, limited)
    claims = (ISSUER, "applicant", "candidate@example.test", "team-a")
    def apply():
        return registration.query(open_directory, "SELECT apply_workbench_registration(%s,%s,%s,%s)", claims)[0][0]

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda _: apply(), range(3))) == ["pending"] * 3
    with postgres.connect(db_path) as db:
        target = db.execute("SELECT account_id FROM workbench_registrations").fetchone()[0]
        def approve():
            return registration.query(open_directory, "SELECT decide_workbench_registration(%s,%s,%s,%s,%s)",
                                      (ISSUER, "subject-one", "team-a", target, "approved"))[0][0]
        db.execute("ALTER TABLE workbench_registration_events ADD CONSTRAINT test_event_atomicity CHECK (state <> 'approved')")
        with pytest.raises(CheckViolation):
            approve()
        assert db.execute("SELECT state FROM workbench_registrations").fetchone() == ("pending",)
        assert db.execute("SELECT project_id FROM invited_project_members WHERE account_id=%s", (target,)).fetchall() == []
        db.execute("ALTER TABLE workbench_registration_events DROP CONSTRAINT test_event_atomicity")
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(lambda _: approve(), range(2))) == ["approved"] * 2
        assert db.execute("SELECT actor_id,state FROM workbench_registration_events ORDER BY id").fetchall() == [
            (target, "pending"), (owner, "approved")]
        db.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
        with pytest.raises(gateway.DirectoryMaintenance):
            apply()


def test_gateway_application_decisions_and_project_access(registered_site, tmp_path):
    _, limited, _, _ = registered_site
    path, first, other = setup_gateway(tmp_path, limited)
    config = json.loads(path.read_bytes())
    for project in config["projects"]:
        project["public_registration"] = True
    config["routes"] = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-workbench-routes.json").read_text())
    path.write_text(json.dumps(config))
    applicant = {"x-forwarded-user": "applicant", "x-forwarded-email": "candidate@example.test"}
    manager = {"x-forwarded-user": "subject-one", "x-forwarded-email": EMAIL}
    project = first["origin"]
    admin = dict(manager, origin=project)
    member = dict(applicant, origin=project)
    resource = "/api/resource-files/res_benchmark_" + "b" * 64 + "/versions/ver_" + "a" * 32 + "/content"
    preview = "/api/benchmark-resources/libero/tasks/" + "b" * 32 + "/previews"
    comparisons = "/api/protocol-comparisons"
    source = "/api/protocol-comparison-sources/native/libero_native"
    report = comparisons + "/pcr-" + "c" * 64
    calls = []
    def upstream(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, headers={"x-sim-authority-id": first["authority_id"]}, stream=httpx.ByteStream(b"sample"))

    async def flow():
        app = gateway.create_gateway(path)
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as peer:
            original = app.state.http
            app.state.http = peer
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=None), base_url=project) as api:
                assert (await api.get("/access")).status_code == 401
                assert (await api.get("/", headers=member)).headers["location"] == "/access"
                assert "申请加入项目" in (await api.get("/access", headers=member)).text
                assert (await api.post("/api/auth/registration", headers=applicant)).status_code == 403
                assert (await api.post("/api/auth/registration", headers=member, json={"role": "admin"})).status_code == 400
                assert (await api.post("/api/auth/registration", headers=member)).json()["state"] == "pending"
                assert (await api.get("/api/auth/registrations", headers=member)).status_code == 403
                assert (await api.get(resource, headers=member)).status_code == 403
                assert (await api.get(source, headers=member)).status_code == 403
                listing = (await api.get("/api/auth/registrations", headers=manager)).json()["items"]
                action = "/api/auth/registrations/" + listing[0]["account_id"]
                assert (await api.post(action + "/approve", headers=member)).status_code == 403
                assert (await api.post(other["origin"] + action + "/approve", headers=dict(manager, origin=other["origin"]))).status_code == 404
                assert "批准为普通成员" in (await api.get("/access", headers=manager)).text
                assert (await api.post(action + "/approve", headers=dict(admin, accept="text/html"))).status_code == 303
                assert (await api.get("/api/auth/session", headers=member)).json()["site_owner"] is False
                assert (await api.get(other["origin"] + resource, headers=applicant)).status_code == 403
                assert (await api.get(resource, headers=member)).status_code == 200
                assert (await api.post(preview, headers=member)).status_code == 200
                assert (await api.post(preview + "/run-1/cancel", headers=member)).status_code == 200
                assert (await api.get(source, headers=member)).status_code == 200
                assert (await api.post(comparisons, headers=member)).status_code == 200
                assert (await api.get(report + "/export", headers=member)).status_code == 200
                assert (await api.get(other["origin"] + report, headers=applicant)).status_code == 403
                assert (await api.post(action + "/revoke", headers=admin)).json()["state"] == "revoked"
                assert (await api.get(resource, headers=member)).status_code == 403
                assert (await api.get(report, headers=member)).status_code == 403
                assert (await api.post("/api/auth/registration", headers=member)).json()["state"] == "revoked"
                assert calls == [("GET", resource), ("POST", preview), ("POST", preview + "/run-1/cancel"),
                                 ("GET", source), ("POST", comparisons), ("GET", report + "/export")]
                other_origin = other["origin"]
                assert (await api.post(other_origin + "/api/auth/registration", headers=dict(applicant, origin=other_origin))).json()["state"] == "pending"
                assert (await api.post(other_origin + action + "/reject", headers=dict(manager, origin=other_origin))).json()["state"] == "rejected"
                assert (await api.get(other_origin + resource, headers=applicant)).status_code == 403
            app.state.http = original
        rebuilt = gateway.create_gateway(path)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rebuilt, client=None), base_url=project) as api:
            assert (await api.get("/api/auth/registration", headers=member)).json()["state"] == "revoked"
            assert "申请已被拒绝" in (await api.get(other["origin"] + "/access", headers=applicant)).text
            assert (await api.get("/api/auth/session", headers=manager)).json()["site_owner"] is True
            for base, owner in ((project, admin), (other["origin"], dict(manager, origin=other["origin"]))):
                assert (await api.post(base + action + "/approve", headers=owner)).json()["state"] == "approved"

    asyncio.run(flow())
