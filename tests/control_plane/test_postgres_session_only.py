"""Session-only project grants through the production resolver and gateway, with synthetic identities."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import pytest

from local_platform.identity import directory, gateway
from local_platform.migration.importer import activate
from local_platform.persistence import postgres


ISSUER = "https://issuer.example.test/oidc"
EMAIL = "invited@example.test"


def binding_inputs(owner, tmp_path):
    with postgres.connect(owner) as db:
        authority = db.execute("SELECT instance_id::text FROM domain_authority").fetchone()[0]
    record = tmp_path / "verified-callback.json"
    record.write_text(json.dumps(dict(issuer=ISSUER, verified_email=EMAIL, subject="subject-one", project="team-a")))
    record.chmod(0o600)
    return dict(authority=authority, project="team-a", issuer=ISSUER, email=EMAIL, verified_callback=record)


def test_audited_workbench_access_keeps_the_bound_identity(active_invitation, tmp_path):
    from psycopg.errors import CheckViolation

    owner = active_invitation
    inputs = binding_inputs(owner, tmp_path)
    account = directory.bind_session_only(owner, **inputs)
    del inputs["verified_callback"]
    claims = (owner, ISSUER, "subject-one", EMAIL)
    with pytest.raises(ValueError, match="selected project"):
        directory.set_workbench_member(owner, **(inputs | {"project": "team-b"}), enable=True)
    with postgres.connect(owner) as db:
        db.execute("ALTER TABLE workbench_access_events ADD CONSTRAINT reject_enable CHECK (operation<>'workbench-member-enable')")
        with pytest.raises(CheckViolation):
            directory.set_workbench_member(owner, **inputs, enable=True)
        assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
        db.execute("ALTER TABLE workbench_access_events DROP CONSTRAINT reject_enable")
        with ThreadPoolExecutor(max_workers=3) as pool:
            changes = list(pool.map(lambda _: directory.set_workbench_member(owner, **inputs, enable=True), range(3)))
        assert sorted(changes) == [False, False, True]
        assert gateway.project_access(*claims) == (account, {"team-a": "member"})
        assert gateway.project_access(owner, ISSUER, "different-subject", EMAIL) == (None, {})
        assert directory.set_workbench_member(owner, **inputs, enable=False)
        assert not directory.set_workbench_member(owner, **inputs, enable=False)
        assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
        assert db.execute("SELECT operation,status FROM workbench_access_events ORDER BY id").fetchall() == [
            ("session-only-bind", 201), ("workbench-member-enable", 201), ("workbench-member-revert", 200),
        ]


def test_upgrade_binding_audit_and_gateway_rollback(empty_postgres_target, tmp_path, monkeypatch):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    owner = empty_postgres_target
    legacy_role = "legacy_gw_" + uuid4().hex
    limited = tmp_path / "gateway-db"
    limited.write_text(make_conninfo(owner.read_text(), options="-c role=" + legacy_role))
    limited.chmod(0o600)
    # Upgrade an actual shared v23 catalog, before the identity and business schemas diverged.
    with monkeypatch.context() as legacy:
        baseline = postgres._versions()[:postgres.IDENTITY_BASE_VERSION]
        legacy.setattr(postgres, "_versions", lambda scope: baseline)
        assert postgres.migrate(owner) == 23
        activate(owner, empty=True)
    with postgres.connect(owner) as db:
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(legacy_role)))
        try:
            for grant in ("USAGE ON SCHEMA sim_platform", "SELECT(singleton,state),UPDATE(singleton) ON domain_authority",
                          "EXECUTE ON FUNCTION resolve_workbench_invite(text,text,text)"):
                db.execute(sql.SQL("GRANT " + grant + " TO {}").format(sql.Identifier(legacy_role)))
            ordinary = db.execute("INSERT INTO invited_accounts(issuer,email) VALUES(%s,'member@example.test') RETURNING id",
                                  (ISSUER,)).fetchone()[0]
            db.execute("INSERT INTO invited_project_members VALUES(%s,'team-a')", (ordinary,))
            old_identity = (limited, ISSUER, "ordinary-sub", "member@example.test")
            assert gateway.project_access(*old_identity) == (ordinary, {"team-a": "member"})
            assert postgres.migrate(owner, scope="identity") == len(postgres._versions("identity"))
            postgres.require_schema(db, scope="identity")
            with pytest.raises(RuntimeError, match="Incompatible PostgreSQL schema"):
                postgres.require_schema(db)
            with pytest.raises(RuntimeError, match="Unknown or altered PostgreSQL schema"):
                postgres.migrate(owner)
            assert gateway.project_access(*old_identity) == (ordinary, {"team-a": "member"})
            assert gateway.membership(*old_identity) == (ordinary, {"team-a"})
            inputs = binding_inputs(owner, tmp_path)
            with ThreadPoolExecutor(max_workers=3) as pool:
                accounts = list(pool.map(lambda _: directory.bind_session_only(owner, **inputs), range(3)))
            assert len(set(accounts)) == 1
            account = accounts[0]
            assert db.execute("SELECT project_id,access_mode FROM invited_project_members WHERE account_id=%s",
                              (account,)).fetchall() == [("team-a", "session_only")]
            claims = (limited, ISSUER, "subject-one", EMAIL)
            assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
            assert gateway.membership(*claims) == (None, set())  # exact deployed legacy gateway query
            assert gateway.project_access(limited, ISSUER, "another-sub", EMAIL) == (None, {})
            assert gateway.project_access(limited, ISSUER, "subject-one", "uninvited@example.test") == (None, {})
            assert gateway.project_access(limited, ISSUER + "/other", "subject-one", EMAIL) == (None, {})
            with pytest.raises(ValueError, match="ordinary invitation"):
                directory.invite(owner, ISSUER, EMAIL, ["team-a"])
            assert db.execute("SELECT account_id,operation,status FROM workbench_access_events").fetchall() == [
                (account, "session-only-bind", 201)]
            other_mailbox = "other-mailbox@example.test"
            other_callback = tmp_path / "other-verified-callback.json"
            other_callback.write_text(json.dumps(dict(issuer=ISSUER, verified_email=other_mailbox,
                                                       subject="subject-one", project="team-b")))
            other_callback.chmod(0o600)
            with pytest.raises(ValueError, match="existing invitation"):
                directory.bind_session_only(owner, **(inputs | dict(
                    email=other_mailbox, project="team-b", verified_callback=other_callback)))
            assert db.execute("SELECT count(*) FROM invited_accounts WHERE subject='subject-one'").fetchone() == (1,)
            with postgres.connect(limited) as gw:
                assert not gw.execute("SELECT has_table_privilege(current_user,'invited_accounts','INSERT')").fetchone()[0]
            monkeypatch.setattr(sys, "argv", ["directory", "--credential-file", str(owner), "revoke",
                                              "--issuer", ISSUER, "--email", EMAIL])
            directory.main()
            assert gateway.project_access(*claims) == (None, {})
            assert gateway.membership(*old_identity) == (ordinary, {"team-a"})
            with pytest.raises(ValueError, match="existing invitation"):
                directory.bind_session_only(owner, **inputs)
            assert db.execute("SELECT count(*) FROM workbench_access_events WHERE account_id=%s", (account,)).fetchone() == (1,)
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(legacy_role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(legacy_role)))


def test_binding_refuses_conflicts_and_rolls_back_with_audit(active_invitation, tmp_path, monkeypatch, capsys):
    from psycopg.errors import CheckViolation

    owner = active_invitation
    inputs = binding_inputs(owner, tmp_path)
    for changed in ({"email": "uninvited@example.test"}, {"issuer": ISSUER + "/other"},
                    {"project": "team-b"}, {"authority": str(uuid4())}):
        with pytest.raises(ValueError):
            directory.bind_session_only(owner, **(inputs | changed))
    inputs["verified_callback"].chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        directory.bind_session_only(owner, **inputs)
    inputs["verified_callback"].chmod(0o600)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o750)
    with pytest.raises(ValueError, match="private callback directory"):
        directory.bind_session_only(owner, **(inputs | {"verified_callback": shared / "observation"}))
    with postgres.connect(owner) as db:
        db.execute("UPDATE domain_authority SET state='FROZEN'")
        with pytest.raises(ValueError, match="active invitation directory"):
            directory.bind_session_only(owner, **inputs)
        db.execute("UPDATE domain_authority SET state='ACTIVE'")
        db.execute("ALTER TABLE workbench_access_events ADD CHECK (operation <> 'session-only-bind')")
        with pytest.raises(CheckViolation):
            directory.bind_session_only(owner, **inputs)
        args = ["directory", "--credential-file", str(owner), "bind-session-only", "--authority", inputs["authority"],
                "--project", inputs["project"], "--issuer", ISSUER, "--email", EMAIL,
                "--verified-callback-file", str(inputs["verified_callback"])]
        monkeypatch.setattr(sys, "argv", args)
        with pytest.raises(SystemExit) as failed:
            directory.main()
        assert failed.value.code == 1
        assert capsys.readouterr().err == "Session-only binding rejected (CheckViolation).\n"
        for table in ("invited_accounts", "invited_project_members", "workbench_access_events"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone() == (0,)
        ordinary = directory.invite(owner, ISSUER, EMAIL, ["team-b"])
        with pytest.raises(ValueError, match="existing invitation"):
            directory.bind_session_only(owner, **inputs)
        assert gateway.membership(owner, ISSUER, "subject-one", EMAIL) == (ordinary, {"team-b"})


def test_session_only_http_permissions_and_audit(active_invitation, tmp_path):
    owner = active_invitation
    account = directory.bind_session_only(owner, **binding_inputs(owner, tmp_path))
    directory.invite(owner, ISSUER, "normal@example.test", ["team-a"])
    configuration = Path(__file__).resolve().parents[2] / "config/kubernetes"
    config = json.loads((configuration / "invited-projects.example.json").read_bytes())
    token = tmp_path / "test-upstream-token"
    token.write_text(uuid4().hex)
    for project in config["projects"]:
        project["token_file"] = str(token)
    config["projects"][0]["session_only_landing"] = True
    config["routes"] = json.loads((configuration / "invited-workbench-routes.json").read_bytes())
    config_path = tmp_path / "gateway.json"
    config_path.write_text(json.dumps(dict(config, issuer=ISSUER, directory_credential_file=str(owner))))
    app = gateway.create_gateway(config_path)
    project, other = config["projects"]
    outbound = []
    catalog_item = "a" * 32
    catalog = "/api/benchmark-resources/libero"
    scene_summaries = ("POST", "/api/scene-compositions/summaries")
    package = f"/api/resource-packages/res_{'b' * 32}/versions/ver_{'c' * 32}/export"
    qualifications = [
        ("POST", f"/api/models/pretrained/{algorithm}/validate")
        for algorithm in ("pi05-libero", "oft-libero10", "groot17-libero10")
    ] + [("POST", f"/api/native-models/{suite}/validate") for suite in ("robotwin", "robocasa")]
    training_id = str(uuid4())
    training_routes = [("POST", "/api/trainings"), ("GET", "/api/trainings"),
                       ("GET", "/api/datasets/dataset-test/training-options"),
                       ("GET", "/api/trainings/" + training_id),
                       ("POST", "/api/trainings/" + training_id + "/cancel"),
                       ("GET", "/api/trainings/" + training_id + "/files/checkpoint.pt")]
    denied = [
        *training_routes,
        ("GET", "/"), ("HEAD", "/"), ("GET", "/assets/main.js"), ("HEAD", "/assets/main.css"),
        ("GET", "/favicon.ico"), ("GET", "/api/overview"), ("GET", "/api/v2/tasks/" + str(uuid4())),
        ("POST", "/api/runs"), ("POST", "/api/v2/tasks/" + str(uuid4()) + "/cancel"),
        ("GET", "/api/resources"), ("POST", "/api/resources"), ("GET", "/api/resource-files/sample"),
        ("GET", "/api/datasets"), ("GET", "/api/auth/logout"), ("POST", "/api/auth/session"),
        ("GET", f"{catalog}/asset/{catalog_item}"), ("GET", package), scene_summaries, *qualifications,
    ]

    def upstream(request):
        outbound.append((request.method, request.url.path))
        return httpx.Response(200, headers={"x-sim-authority-id": project["authority_id"]},
                              stream=httpx.ByteStream(b"fixture"))

    async def visit():
        claims = {"x-forwarded-user": "subject-one", "x-forwarded-email": EMAIL, "origin": project["origin"]}
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as peer:
            app.state.http = peer
            async with httpx.AsyncClient(base_url=project["origin"], transport=httpx.ASGITransport(app=app, client=None)) as api:
                assert (await api.get("/api/auth/session")).status_code == 401
                session = await api.get("/api/auth/session", headers=claims)
                assert session.status_code == 200 and "no-store" in session.headers["cache-control"]
                assert session.json() == dict(authenticated=True, mode="oidc", access_mode="session_only", project="team-a",
                                              can_register_resources=False, projects=[
                                                  {k: project[k] for k in ("id", "name", "origin")}])
                navigation = {"accept": "text/html,application/xhtml+xml", "sec-fetch-mode": "navigate"}
                page = await api.get("/api/auth/session", headers=claims | navigation)
                assert page.status_code == 200 and '<form method="post" action="/api/auth/logout">' in page.text
                assert "退出登录" in page.text and "no-store" in page.headers["cache-control"]
                login = await api.get("/signed-out", headers=navigation)
                assert 'href="/oauth2/start?rd=%2Fapi%2Fauth%2Fsession"' in login.text
                assert "已退出工作台" not in login.text
                assert "form-action 'self'" in login.headers["content-security-policy"]
                ordinary_landing = await api.get(other["origin"] + "/signed-out", headers=navigation)
                assert 'href="/oauth2/start?rd=%2F"' in ordinary_landing.text
                finish = await api.post("/api/auth/logout", headers=claims | navigation)
                assert finish.status_code == 303 and finish.headers["location"] == "/oauth2/sign_out?rd=%2Fsigned-out"
                for method, path in denied:
                    assert (await api.request(method, path, headers=claims)).status_code == 403, (method, path)
                assert (await api.get(other["origin"] + "/api/auth/session", headers=claims)).status_code == 403
                assert (await api.post("/api/auth/logout", headers=claims | {"origin": other["origin"]})).status_code == 403
                logout = await api.post("/api/auth/logout", headers=claims)
                assert logout.status_code == 200 and logout.json()["redirect"] == "/oauth2/sign_out?rd=%2Fsigned-out"
                assert (await api.get("/signed-out")).status_code == 200
                assert outbound == []
                normal = {"x-forwarded-user": "normal-subject", "x-forwarded-email": "normal@example.test"}
                assert (await api.get("/api/auth/session", headers=normal)).json()["can_register_resources"] is True
                landing = await api.get("/api/auth/session", headers=normal | navigation)
                assert landing.status_code == 303 and landing.headers["location"] == "/"
                allowed = [
                    ("GET", "/"), ("GET", "/assets/main.js"), ("GET", "/api/resources"),
                    ("GET", f"{catalog}/asset/{catalog_item}"), ("GET", f"{catalog}/task/{catalog_item}"),
                    ("GET", f"{catalog}/assets/{catalog_item}/bundle"),
                    ("GET", f"{catalog}/tasks/{catalog_item}/previews"), ("GET", package),
                    scene_summaries, *qualifications,
                    ("POST", "/api/libero-executions/exec-a/streams/stream-b/execute"),
                    ("GET", "/api/runs/run-a/logs"), ("POST", "/api/generations"),
                    ("GET", "/api/datasets/dataset-a/episodes/episode-a/frame"),
                    ("POST", "/api/datasets/dataset-a/exports"), ("POST", "/api/datasets/import"),
                ]
                for method, path in allowed:
                    assert (await api.request(method, path, headers=normal | {"origin": project["origin"]})).status_code == 200
                for method, path in (("PUT", "/api/settings"), ("POST", "/api/v2/tasks"),
                                     ("POST", "/api/capture-sessions"), ("GET", "/api/v2/artifacts/a/revisions/1"),
                                     ("GET", f"{catalog}/task-packs/{catalog_item}"), ("GET", f"{catalog}/asset/bad-id"),
                                     ("POST", f"{catalog}/tasks/{catalog_item}/previews"),
                                     ("POST", "/api/resource-packages/import"),
                                     ("POST", "/api/models/pretrained/other/validate"),
                                     ("GET", "/api/native-models/robotwin/validate"),
                                     ("POST", "/api/native-models/libero/validate")):
                    assert (await api.request(method, path, headers=normal | {"origin": project["origin"]})).status_code == 403
                for method, path in training_routes:
                    assert (await api.request(method, path, headers=normal | {"origin": project["origin"]})).status_code == 403
                    assert (await api.request(method, other["origin"] + path, headers=normal | {"origin": other["origin"]})).status_code == 403
                assert outbound == allowed

    asyncio.run(visit())
    with postgres.connect(owner) as db:
        observed = db.execute("SELECT project_id,method,operation,status FROM workbench_access_events WHERE account_id=%s ORDER BY id",
                              (account,)).fetchall()
        assert observed == [
            ("team-a","ADMIN","session-only-bind",201), ("team-a","GET","session-only-session",200),
            ("team-a","GET","session-only-session",200), ("team-a","POST","logout",303),
            *(("team-a",method,"session-only-denied",403) for method, _ in denied),
            ("team-b","GET","project-access",403), ("team-a","POST","origin-check",403), ("team-a","POST","logout",200)]
