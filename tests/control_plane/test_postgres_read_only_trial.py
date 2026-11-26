"""Role transitions, immutable audit and minimum gateway access for an invited trial."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import pytest
from psycopg.errors import CheckViolation

from local_platform.identity import directory, gateway
from local_platform.migration.importer import activate
from local_platform.persistence import postgres
from tests.control_plane.test_postgres_session_only import EMAIL, ISSUER, binding_inputs


def bind(owner, tmp_path):
    inputs = binding_inputs(owner, tmp_path)
    account = directory.bind_session_only(owner, **inputs)
    inputs.pop("verified_callback")
    return account, inputs


def test_trial_cli_transition_requires_bound_account_and_is_reversible(empty_postgres_target, tmp_path, monkeypatch, capsys):
    owner = empty_postgres_target
    versions = postgres._versions()
    with monkeypatch.context() as patch:
        patch.setattr(postgres, "_versions", lambda: versions[:24])
        assert postgres.migrate(owner) == 24
        activate(owner, empty=True)
        account, inputs = bind(owner, tmp_path)
        ordinary = directory.invite(owner, ISSUER, "ordinary@example.test", ["team-b"])
    assert postgres.migrate(owner) == len(versions)
    claims = (owner, ISSUER, "subject-one", EMAIL)
    assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
    assert gateway.membership(owner, ISSUER, "ordinary-sub", "ordinary@example.test") == (ordinary, {"team-b"})

    deadline = datetime.now(timezone.utc) + timedelta(minutes=5)
    trial = dict(inputs, expires_at=deadline, start=True)
    for conflicts in (
        {"authority": uuid4()}, {"issuer": ISSUER + "/other"}, {"email": "ordinary@example.test"},
        {"project": "team-b"}, {"expires_at": deadline.replace(tzinfo=None)},
        {"expires_at": deadline - timedelta(minutes=6)},
    ):
        with pytest.raises(ValueError):
            directory.set_read_only_trial(owner, **(trial | conflicts))
    with postgres.connect(owner) as db:
        db.execute("UPDATE domain_authority SET state='FROZEN'")
        with pytest.raises(ValueError, match="active invitation directory"):
            directory.set_read_only_trial(owner, **trial)
        db.execute("UPDATE domain_authority SET state='ACTIVE'")
        db.execute("ALTER TABLE workbench_access_events ADD CONSTRAINT reject_start CHECK (operation<>'trial-read-only-start')")
        with pytest.raises(CheckViolation):
            directory.set_read_only_trial(owner, **trial)
        assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
        db.execute("ALTER TABLE workbench_access_events DROP CONSTRAINT reject_start")

    with ThreadPoolExecutor(max_workers=3) as pool:
        changes = list(pool.map(lambda _: directory.set_read_only_trial(owner, **trial), range(3)))
    assert sorted(changes) == [False, False, True]
    assert gateway.project_access(*claims) == (account, {"team-a": "trial_read_only"})
    assert gateway.membership(*claims) == (None, set())
    assert gateway.project_access(owner, ISSUER, "subject-one", "changed@example.test") == (None, {})
    assert gateway.project_access(owner, ISSUER, "another-subject", EMAIL) == (None, {})
    with pytest.raises(ValueError, match="ordinary invitation"):
        directory.invite(owner, ISSUER, EMAIL, ["team-b"])
    with pytest.raises(ValueError, match="new deadline"):
        directory.set_read_only_trial(owner, **(trial | {"expires_at": deadline + timedelta(minutes=1)}))
    with pytest.raises(ValueError, match="current trial"):
        directory.set_read_only_trial(owner, **(trial | {"start": False, "expires_at": deadline + timedelta(minutes=1)}))

    cli = ["directory", "--credential-file", str(owner), "end-read-only-trial", "--authority", inputs["authority"],
           "--project", "team-a", "--issuer", ISSUER, "--email", EMAIL, "--expires-at", deadline.isoformat()]
    monkeypatch.setattr(sys, "argv", cli)
    with postgres.connect(owner) as db:
        db.execute("ALTER TABLE workbench_access_events ADD CONSTRAINT reject_end CHECK (operation<>'trial-read-only-end')")
        with pytest.raises(SystemExit) as failed:
            directory.main()
        assert failed.value.code == 1
        assert capsys.readouterr().err == "Read-only trial change rejected (CheckViolation).\n"
        assert gateway.project_access(*claims) == (account, {"team-a": "trial_read_only"})
        db.execute("ALTER TABLE workbench_access_events DROP CONSTRAINT reject_end")
        directory.main()
        directory.main()
        assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
        with pytest.raises(ValueError, match="new deadline"):
            directory.set_read_only_trial(owner, **trial)
        assert db.execute("SELECT issuer,email,subject,active FROM invited_accounts WHERE id=%s", (account,)).fetchone() == (
            ISSUER, EMAIL, "subject-one", True,
        )
        evidence = db.execute("""SELECT project_id,operation,status,trial_expires_at,subject_sha256
                                 FROM workbench_access_events WHERE account_id=%s ORDER BY id""", (account,)).fetchall()
    digest = sha256((ISSUER + "\0subject-one").encode()).hexdigest()
    assert evidence == [
        ("team-a", "session-only-bind", 201, None, digest),
        ("team-a", "trial-read-only-start", 201, deadline, digest),
        ("team-a", "trial-read-only-end", 200, deadline, digest),
    ]


def test_trial_expires_to_session_only_without_management_work(postgres_credentials, tmp_path):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    account, inputs = bind(owner, tmp_path)
    claims = (owner, ISSUER, "subject-one", EMAIL)
    with postgres.connect(owner) as db:
        deadline = db.execute("SELECT clock_timestamp() + interval '1 second'").fetchone()[0]
        assert directory.set_read_only_trial(owner, **inputs, expires_at=deadline, start=True)
        assert gateway.project_access(*claims) == (account, {"team-a": "trial_read_only"})
        db.execute("SELECT pg_sleep(greatest(0, extract(epoch FROM %s-clock_timestamp())) + 0.01)", (deadline,))
        assert gateway.project_access(*claims) == (account, {"team-a": "session_only"})
        assert gateway.membership(*claims) == (None, set())
        assert db.execute("SELECT access_mode,trial_expires_at FROM invited_project_members WHERE account_id=%s",
                          (account,)).fetchone() == ("trial_read_only", deadline)
        assert directory.set_read_only_trial(owner, **inputs, expires_at=deadline, start=False)


def test_trial_http_intersects_normal_route_configuration(postgres_credentials, tmp_path):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    account, inputs = bind(owner, tmp_path)
    deadline = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert directory.set_read_only_trial(owner, **inputs, expires_at=deadline, start=True)
    config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_bytes())
    project, other = config["projects"]
    token = tmp_path / "token"
    token.write_text(uuid4().hex)
    for entry in config["projects"]:
        entry["token_file"] = str(token)
    project["session_only_landing"] = True
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(dict(config, issuer=ISSUER, directory_credential_file=str(owner))))
    app = gateway.create_gateway(path)
    forwarded = []

    def upstream(request):
        forwarded.append((request.method, request.url.path))
        return httpx.Response(200, headers={"x-sim-authority-id": project["authority_id"]}, stream=httpx.ByteStream(b"{}"))

    async def check():
        claims = {"x-forwarded-user": "subject-one", "x-forwarded-email": EMAIL, "origin": project["origin"]}
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as peer:
            app.state.http = peer
            transport = httpx.ASGITransport(app=app, client=None)
            async with httpx.AsyncClient(base_url=project["origin"], transport=transport, headers=claims) as api:
                session = await api.get("/api/auth/session")
                assert session.json()["access_mode"] == "trial_read_only"
                assert [entry["id"] for entry in session.json()["projects"]] == ["team-a"]
                assert session.json()["can_register_resources"] is False
                landing = await api.get("/api/auth/session", headers={"accept": "text/html", "sec-fetch-mode": "navigate"})
                assert landing.status_code == 303 and landing.headers["location"] == "/"
                for url in ("/", "/assets/app.js", "/api/overview", "/api/runs?page=1"):
                    assert (await api.get(url)).status_code == 200
                assert (await api.post("/api/runs")).status_code == 403
                assert (await api.get("/api/datasets")).status_code == 403
                cross = await api.get(other["origin"] + "/")
                assert cross.status_code == 403 and project["origin"] in cross.text
                assert directory.set_read_only_trial(owner, **inputs, expires_at=deadline, start=False)
                assert (await api.get("/api/runs")).status_code == 403
                assert (await api.get("/api/auth/session")).json()["access_mode"] == "session_only"

    asyncio.run(check())
    assert forwarded == [("GET", path) for path in ("/", "/assets/app.js", "/api/overview", "/api/runs")]
    with postgres.connect(owner) as db:
        operations = db.execute("SELECT operation,status FROM workbench_access_events WHERE account_id=%s", (account,)).fetchall()
    assert operations.count(("trial-read-only-denied", 403)) == 2
