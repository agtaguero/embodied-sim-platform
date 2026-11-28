"""Single admitted import, audited scope, and ordinary durable receipt readback."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import CheckViolation, InsufficientPrivilege

from local_platform.identity import directory, gateway
from local_platform.migration.importer import activate
from local_platform.persistence import postgres
from tests.control_plane import test_postgres_artifacts as artifacts
from tests.control_plane import test_postgres_split as split
from tests.control_plane.test_postgres_read_only_trial import bind
from tests.control_plane.test_postgres_session_only import EMAIL, ISSUER


CLAIMS = {"x-forwarded-user": "subject-one", "x-forwarded-email": EMAIL}
UPLOAD = {"Content-Type": "application/zip", "Prefer": "respond-async", "Idempotency-Key": "one-import"}
PATH = gateway.DATASET_IMPORT_PATH
objects = artifacts.objects
api_db = split.api_db
base_rig = split.base_rig


def deadline(minutes=5):
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def setup_gateway(tmp_path, credential, *, enabled=True, authority=None):
    config = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/invited-projects.example.json").read_bytes())
    for entry in config["projects"]:
        token = tmp_path / (entry["id"] + "-token")
        token.write_text(uuid4().hex)
        entry["token_file"] = str(token)
    project, other = config["projects"]
    project.update(allow_import_trial=enabled, session_only_landing=True)
    if authority is not None:
        project["authority_id"] = str(authority)
    path = tmp_path / "trial-gateway.json"
    path.write_text(json.dumps(dict(config, issuer=ISSUER, directory_credential_file=str(credential))))
    return path, project, other


@asynccontextmanager
async def client(app, project, upstream):
    async with app.router.lifespan_context(app):
        # The tests exercise the authenticated private gateway handler. The
        # previously recorded browser/K3s run covers the actual OAuth2 proxy.
        transport = httpx.ASGITransport(app=app, client=None)
        if upstream is None:
            async with httpx.AsyncClient(transport=transport, base_url=project["origin"], headers=CLAIMS) as browser:
                yield browser
        else:
            original = app.state.http
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as peer:
                app.state.http = peer
                async with httpx.AsyncClient(transport=transport, base_url=project["origin"], headers=CLAIMS) as browser:
                    yield browser
            app.state.http = original


def import_id(key=UPLOAD["Idempotency-Key"]):
    return "import-" + sha256(key.encode()).hexdigest()


def test_schema26_grant_revoke_is_audited_and_fenced(empty_postgres_target, tmp_path, monkeypatch):
    owner = empty_postgres_target
    versions = postgres._versions("identity")
    role = "trial_acl_" + uuid4().hex
    with postgres.connect(owner) as db:
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            with monkeypatch.context() as patch:
                patch.setattr(postgres, "_versions", lambda scope: versions[:25])
                assert postgres.migrate(owner, scope="identity") == 25
                activate(owner, empty=True, scope="identity")
                account, binding = bind(owner, tmp_path)
                for grant in ("USAGE ON SCHEMA sim_platform",
                              "EXECUTE ON FUNCTION resolve_workbench_access(text,text,text)",
                              "SELECT(singleton,state),UPDATE(singleton) ON domain_authority"):
                    db.execute(sql.SQL("GRANT " + grant + " TO {}").format(sql.Identifier(role)))
            assert postgres.migrate(owner, scope="identity") == len(postgres._versions("identity"))
            assert db.execute("SELECT has_function_privilege(%s,'workbench_import_trial_scope(uuid,text)','EXECUTE')",
                              (role,)).fetchone() == (True,)
            grant = dict(binding, expires_at=deadline(), start=True)
            for wrong in ({"project": "team-b"}, {"authority": uuid4()}, {"email": "other@example.test"},
                          {"expires_at": deadline(-1)}, {"expires_at": deadline(16)}):
                with pytest.raises(ValueError):
                    directory.set_import_trial(owner, **(grant | wrong))
            db.execute("ALTER TABLE workbench_access_events ADD CONSTRAINT reject_test_grant CHECK (operation<>'trial-import-start')")
            with pytest.raises(CheckViolation):
                directory.set_import_trial(owner, **grant)
            db.execute("ALTER TABLE workbench_access_events DROP CONSTRAINT reject_test_grant")
            assert gateway.project_access(owner, ISSUER, "subject-one", EMAIL) == (account, {"team-a": "session_only"})

            cli = ["directory", "--credential-file", str(owner), "start-import-trial",
                   "--authority", binding["authority"], "--issuer", ISSUER, "--email", EMAIL, "--project", "team-a",
                   "--expires-at", grant["expires_at"].isoformat()]
            monkeypatch.setattr("sys.argv", cli)
            directory.main()
            assert not directory.set_import_trial(owner, **grant)
            assert gateway.membership(owner, ISSUER, "subject-one", EMAIL) == (None, set())
            with pytest.raises(ValueError):
                directory.set_read_only_trial(owner, **grant)
            with pytest.raises(ValueError):
                directory.invite(owner, ISSUER, EMAIL, ["team-b"])
            with pytest.raises(ValueError):
                directory.set_import_trial(owner, **(grant | {"expires_at": deadline(6), "start": False}))

            cli[3] = "end-import-trial"
            directory.main()
            directory.main()
            assert gateway.project_access(owner, ISSUER, "subject-one", EMAIL) == (account, {"team-a": "session_only"})
            with pytest.raises(ValueError):
                directory.set_import_trial(owner, **grant)
            assert db.execute("SELECT operation, status FROM workbench_access_events ORDER BY id").fetchall() == [
                ("session-only-bind", 201), ("trial-import-start", 201), ("trial-import-end", 200),
            ]
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_no_second_write_across_gateway_instances_and_exact_result_scope(active_invitation, tmp_path):
    owner = active_invitation
    account, binding = bind(owner, tmp_path)
    with postgres.connect(owner) as db:
        role = "test_trial_gateway"
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            directory.grant_gateway(owner, role)
            limited = tmp_path / "restricted-directory"
            limited.write_text(make_conninfo(owner.read_text(), options=f"-c role={role}"))
            with postgres.connect(limited) as gateway_db, pytest.raises(InsufficientPrivilege):
                gateway_db.execute("UPDATE invited_project_members SET access_mode='member'")
            path, project, other = setup_gateway(tmp_path, limited)
            receipt_path = gateway.IMPORT_STATUS_PREFIX + import_id()
            inflight = asyncio.Event()
            finish = asyncio.Event()
            writes = []
            reads = []
            assigned = deadline()

            async def upstream(request):
                if request.method == "POST":
                    writes.append(await request.aread())
                    assert request.headers["prefer"] == "respond-async"
                    assert request.headers["idempotency-key"] == UPLOAD["Idempotency-Key"]
                    inflight.set()
                    await asyncio.wait_for(finish.wait(), 5)
                    return httpx.Response(202, headers={"Location": receipt_path, "x-sim-authority-id": project["authority_id"]},
                                          stream=httpx.ByteStream(b'{"status":"QUEUED"}'))
                reads.append(request.url.path)
                return httpx.Response(200, headers={"x-sim-authority-id": project["authority_id"]},
                                      stream=httpx.ByteStream(b'{"status":"QUEUED"}'))

            async def verify():
                async with client(gateway.create_gateway(path), project, upstream) as first, \
                        client(gateway.create_gateway(path), project, upstream) as second:
                    headers = dict(UPLOAD, origin=project["origin"])
                    post = lambda api, **opts: api.post(PATH, headers=headers, **opts)
                    assert (await post(first, content=b"synthetic")).status_code == 403
                    assert directory.set_import_trial(owner, **binding, expires_at=assigned, start=True)
                    session = (await first.get("/api/auth/session")).json()
                    assert session["access_mode"] == "trial_dataset_import" and not session["can_register_resources"]
                    assert [entry["id"] for entry in session["projects"]] == ["team-a"]
                    assert "trial_import_status_url" not in session
                    assert (await first.get(other["origin"] + "/")).status_code == 403
                    assert (await first.post("/api/runs", headers=headers)).status_code == 403
                    assert (await first.get(receipt_path)).status_code == 403
                    assert (await first.post(PATH, content=b"synthetic", headers={"origin": project["origin"]})).status_code == 400
                    assert (await post(first, content=b"x" * (gateway.IMPORT_TRIAL_BYTES + 1))).status_code == 413
                    assert (await post(first, content=b"")).status_code == 400
                    assert not writes

                    pending = asyncio.create_task(post(first, content=b"synthetic"))
                    await asyncio.wait_for(inflight.wait(), 5)
                    try:
                        other_key = headers | {"Idempotency-Key": "concurrent-upload"}
                        conflict = await second.post(PATH, content=b"synthetic", headers=other_key)
                        assert conflict.status_code == 409
                        assert conflict.headers["Location"] == receipt_path
                        assert conflict.json()["import_id"] == import_id()
                        session = await second.get("/api/auth/session")
                        assert session.headers["cache-control"] == "private, no-store"
                        assert session.json()["trial_import_status_url"] == receipt_path
                        for denied in (
                            await second.get(other["origin"] + "/api/auth/session"),
                            await second.get("/api/auth/session", headers={"x-forwarded-email": "other@example.test"}),
                        ):
                            assert denied.status_code == 403 and "trial_import_status_url" not in denied.json()
                    finally:
                        finish.set()
                    accepted = await pending
                    assert accepted.status_code == 202
                    receipt = accepted.headers["x-workbench-request-id"]
                    assert accepted.headers["Location"] == receipt_path
                    repeated, changed, new, own_read = await asyncio.gather(
                        post(second, content=b"synthetic"),
                        post(second, content=b"changed"),
                        second.post(PATH, content=b"synthetic", headers=headers | {"Idempotency-Key": "different-import"}),
                        first.get(receipt_path),
                    )
                    assert [r.status_code for r in (repeated, changed, new, own_read)] == [200, 409, 409, 200]
                    assert repeated.headers["x-workbench-request-id"] == receipt
                    assert repeated.headers["Location"] == receipt_path
                    assert changed.headers["Location"] == new.headers["Location"] == receipt_path
                    assert (await first.get(gateway.IMPORT_STATUS_PREFIX + import_id("other"))).status_code == 403
                    assert writes == [b"synthetic"] and reads == [receipt_path, receipt_path]
                    assert directory.set_import_trial(owner, **binding, expires_at=assigned, start=False)
                    assert (await post(second, content=b"synthetic")).status_code == 403
                    assert (await first.get(receipt_path)).status_code == 403
                    assert "trial_import_status_url" not in (await first.get("/api/auth/session")).json()
                    return receipt

            receipt = asyncio.run(verify())
            rows = db.execute("""SELECT method,operation,status,request_id::text,trial_import_id
                                  FROM workbench_access_events
                                  WHERE request_id=%s OR operation IN ('trial-import-start','trial-import-end') ORDER BY id""",
                              (receipt,)).fetchall()
            assert rows == [
                ("ADMIN", "trial-import-start", 201, None, None),
                ("POST", "trial-dataset-import", 102, receipt, import_id()),
                ("POST", "trial-dataset-import", 202, receipt, None),
                ("ADMIN", "trial-import-end", 200, None, import_id()),
            ]
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_pending_body_cannot_enter_a_replacement_grant_or_pass_expiry(active_invitation, tmp_path):
    owner = active_invitation
    account, binding = bind(owner, tmp_path)
    path, project, _ = setup_gateway(tmp_path, owner)
    original = deadline()
    assert directory.set_import_trial(owner, **binding, expires_at=original, start=True)
    calls = []

    async def upstream(request):
        calls.append(request)
        return httpx.Response(500)

    async def verify():
        async with client(gateway.create_gateway(path), project, upstream) as browser:
            replacement = datetime.now(timezone.utc) + timedelta(seconds=1.2)

            async def suspended_upload():
                yield b"small "
                assert directory.set_import_trial(owner, **binding, expires_at=original, start=False)
                assert directory.set_import_trial(owner, **binding, expires_at=replacement, start=True)
                yield b"fixture"

            headers = dict(UPLOAD, origin=project["origin"])
            assert (await browser.post(PATH, headers=headers, content=suspended_upload())).status_code == 403
            assert gateway.import_trial_scope(owner, account, "team-a") == (replacement, None)

            async def late_upload():
                yield b"short "
                await asyncio.sleep(max(0, (replacement - datetime.now(timezone.utc)).total_seconds()) + 0.02)
                yield b"file"

            assert (await browser.post(PATH, headers=headers, content=late_upload())).status_code == 403
            assert (await browser.get("/api/auth/session")).json()["access_mode"] == "session_only"
            assert directory.set_import_trial(owner, **binding, expires_at=replacement, start=False)
    asyncio.run(verify())
    assert not calls


@pytest.mark.parametrize(("failure", "initial_status"), [(httpx.ConnectError, 503), (httpx.ReadTimeout, 503), (None, 422)])
def test_gateway_opt_in_and_unconfirmed_submission_only_read_back(active_invitation, tmp_path, failure, initial_status):
    owner = active_invitation
    account, binding = bind(owner, tmp_path)
    assigned = deadline()
    directory.set_import_trial(owner, **binding, expires_at=assigned, start=True)
    path, project, _ = setup_gateway(tmp_path, owner, enabled=False)
    calls = []
    receipt_path = gateway.IMPORT_STATUS_PREFIX + import_id()

    async def peer(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            if failure:
                raise failure("synthetic transport failure")
            return httpx.Response(422, headers={"x-sim-authority-id": project["authority_id"]},
                                  stream=httpx.ByteStream(b'{"detail":"synthetic rejected archive"}'))
        if len(calls) == 2:
            return httpx.Response(404, headers={"x-sim-authority-id": project["authority_id"]}, stream=httpx.ByteStream(b"{}"))
        raise httpx.ConnectTimeout("synthetic failed status readback")

    async def verify():
        headers = dict(UPLOAD, origin=project["origin"])
        async with client(gateway.create_gateway(path), project, peer) as browser:
            assert (await browser.get("/api/auth/session")).json()["access_mode"] == "session_only"
            assert (await browser.post(PATH, headers=headers, content=b"fixture")).status_code == 403
            assert gateway.import_trial_scope(owner, account, "team-a") == (assigned, None)
        enabled_path, _, _ = setup_gateway(tmp_path, owner)
        async with client(gateway.create_gateway(enabled_path), project, peer) as browser:
            first = await browser.post(PATH, headers=headers, content=b"fixture")
            retry = await browser.post(PATH, headers=headers, content=b"fixture")
            failed_readback = await browser.post(PATH, headers=headers, content=b"fixture")
            assert first.status_code == initial_status
            assert retry.status_code == failed_readback.status_code == 503
            assert retry.json()["upstream_status"] == 404
            receipt = first.headers["x-workbench-request-id"]
            for response in (first, retry, failed_readback):
                assert response.headers["x-workbench-request-id"] == receipt
                assert response.headers["Location"] == receipt_path
            return receipt

    receipt = asyncio.run(verify())
    assert calls == [("POST", PATH), ("GET", receipt_path), ("GET", receipt_path)]
    with postgres.connect(owner) as db:
        assert db.execute("""SELECT operation,status,request_id::text,trial_import_id FROM workbench_access_events
                             WHERE operation IN ('trial-dataset-import','trial-import-readback') ORDER BY id""").fetchall() == [
            ("trial-dataset-import", 102, receipt, import_id()),
            ("trial-dataset-import", initial_status, receipt, None),
            ("trial-import-readback", 404, None, None),
            ("trial-import-readback", 503, None, None),
        ]


def test_async_admission_creates_one_task_and_private_cancel_drains_queue(
        postgres_credentials, active_invitation, tmp_path, monkeypatch, base_rig, api_db, objects):
    from local_platform.app.split_api import create_api

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    invitation = active_invitation
    _, binding = bind(invitation, tmp_path)
    assigned = deadline()
    assert directory.set_import_trial(invitation, **binding, expires_at=assigned, start=True)
    with postgres.connect(owner) as db:
        authority = db.execute("SELECT instance_id FROM domain_authority").fetchone()[0]
        db.execute("UPDATE queue_limits SET capacity=1,queue_wait_seconds=120")
        db.execute("SELECT configure_project_object_quota('default',65536,1048576)")
    settings, project, _ = setup_gateway(tmp_path, invitation, authority=authority)
    config, config_path = split.split_config(base_rig, tmp_path)
    profile = replace(base_rig.profile, handlers=("cli.dataset_transfer", "dataset.preview"))
    config = replace(config, profiles={profile.id: profile}, routes={"dataset_import": profile.id},
                     artifact_backend="s3", volumes=(), controller_input_root=None, controller_output_root=None)
    doc = asdict(config)
    config_path.write_text(json.dumps({**doc, "schema": "sim-platform-cluster.v1", "profiles": list(doc["profiles"].values())}))
    token = Path(project["token_file"]).read_text()
    for key, value in {"SIM_PLATFORM_AUTH_TOKEN": token, "SIM_PLATFORM_CLUSTER_CONFIG": config_path,
                       "SIM_PLATFORM_DOMAIN_BACKEND": "postgresql", "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
                       "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": objects[0], "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1",
                       "SIM_PLATFORM_ALLOWED_HOSTS": "team-a-web.team-a.svc,testserver",
                       "SIM_PLATFORM_DATA": tmp_path / "isolated-api"}.items():
        monkeypatch.setenv(key, str(value))

    zip_bytes = BytesIO()
    with ZipFile(zip_bytes, "w") as archive:
        # Admission seals the raw input. Decoding and publication were exercised
        # by the real K3s browser evidence. This regression never starts a Worker.
        archive.writestr("manifest.json", '{"name":"single synthetic admission"}')
    payload = zip_bytes.getvalue()
    workbench = create_api()
    calls = []

    async def verify():
        async with workbench.router.lifespan_context(workbench):
            transport = httpx.ASGITransport(app=workbench, client=None)
            async with httpx.AsyncClient(transport=transport, base_url=project["upstream"]) as internal:
                async def peer(request):
                    calls.append((request.method, request.url.path))
                    response = await internal.send(request)
                    return httpx.Response(response.status_code, headers=response.headers,
                                          stream=httpx.ByteStream(response.content))

                async with client(gateway.create_gateway(settings), project, peer) as browser:
                    headers = dict(UPLOAD, origin=project["origin"])
                    accepted = await browser.post(PATH, headers=headers, content=payload)
                    assert accepted.status_code == 202, accepted.text
                    status = accepted.headers["location"]
                    receipt = accepted.json()
                    assert receipt["status"] == "QUEUED" and status == receipt["status_url"]
                    replay = await browser.post(PATH, headers=headers, content=payload)
                    assert replay.status_code == 200 and replay.json() == receipt
                    assert replay.headers["x-workbench-request-id"] == accepted.headers["x-workbench-request-id"]
                    assert directory.set_import_trial(invitation, **binding, expires_at=assigned, start=False)
                    assert (await browser.post(PATH, headers=headers, content=payload)).status_code == 403
                    assert (await browser.get(status)).status_code == 403

                auth = {"Authorization": "Bearer " + token}
                task_url = "/api/v2/tasks/" + receipt["task_id"]
                queued = (await internal.get(task_url, headers=auth)).json()
                assert queued["status"] == "QUEUED"
                cancelled = await internal.post(task_url + "/cancel", headers=auth | {"Idempotency-Key": "cancel-test"},
                                                json={"expected_revision": queued["revision"]})
                assert cancelled.status_code == 202
                assert (await internal.get(task_url, headers=auth)).json()["status"] == "CANCELLED"
                return receipt["task_id"], status

    task_id, status = asyncio.run(verify())
    assert calls == [("POST", PATH), ("GET", status)]
    with postgres.connect(owner) as db:
        assert db.execute("SELECT id::text,status,pool_id FROM tasks").fetchall() == [(task_id, "CANCELLED", "cpu")]
        assert db.execute("SELECT count(*) FROM remote_attempts").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM input_reservations").fetchone() == (0,)
        assert db.execute("SELECT queued FROM queue_limits ORDER BY category").fetchall() == [(0,), (0,)]
        assert db.execute("SELECT archive_sha256 FROM dataset_import_requests").fetchall() == [(sha256(payload).hexdigest(),)]
    assert objects[1].client.list_object_versions(Bucket=objects[1].bucket)["Versions"]
