"""Real PostgreSQL and a versioned S3-compatible service in disposable test buckets."""

from contextlib import ExitStack, closing
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from local_platform.cluster_execution.artifact_store.materialize import import_files, materialize
from local_platform.cluster_execution.artifact_store.storage import MIB, ObjectVersionMissing, S3Versions
from local_platform.cluster_execution.artifact_store.repository import ArtifactStore, parse_ref
from local_platform.cluster_execution.artifact_store.transfers import Transfers
from local_platform.migration.importer import activate
from tests.cluster_execution import test_postgres_tasks as tasks
from tests.control_plane import test_postgres_split as split

controllers = tasks.controllers
base_rig = tasks.base_rig
api_db = split.api_db


@pytest.fixture
def objects(tmp_path):
    path = os.environ.get("SIM_PLATFORM_TEST_ARTIFACT_CREDENTIAL_FILE")
    if not path:
        pytest.skip("A dedicated versioned S3 test service was not configured")
    settings = json.loads(Path(path).read_bytes())
    with closing(S3Versions(path, allow_http=True)) as admin:
        bucket = "sim-test-" + uuid4().hex
        admin.client.create_bucket(Bucket=bucket)
        admin.client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        credential = tmp_path / "object-credential"
        with credential.open("xb") as target:
            credential.chmod(0o600)
            target.write(json.dumps({**settings, "bucket": bucket}).encode())
        try:
            with closing(S3Versions(credential, allow_http=True)) as storage:
                yield credential, storage
        finally:
            for page in admin.client.get_paginator("list_multipart_uploads").paginate(Bucket=bucket):
                for item in page.get("Uploads", []):
                    admin.client.abort_multipart_upload(Bucket=bucket, Key=item["Key"], UploadId=item["UploadId"])
            for page in admin.client.get_paginator("list_object_versions").paginate(Bucket=bucket):
                for item in page.get("Versions", []) + page.get("DeleteMarkers", []):
                    admin.client.delete_object(Bucket=bucket, Key=item["Key"], VersionId=item["VersionId"])
            admin.client.delete_bucket(Bucket=bucket)


def info(path, data):
    return {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}


@pytest.mark.parametrize("stream", [False, True])
def test_exact_version_read_distinguishes_missing_and_temporary_errors(objects, stream):
    from io import BytesIO
    from botocore.exceptions import ClientError
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    _, storage = objects
    data = b"short read"
    version = storage.client.put_object(Bucket=storage.bucket, Key="sample", Body=data)["VersionId"]
    checksum = hashlib.sha256(data).hexdigest()
    def read():
        if stream:
            return len(b"".join(storage.chunks("sample", version, len(data), checksum)))
        return storage.exact("sample", version, len(data), checksum)

    with Stubber(storage.client) as stub:
        for code, status, headers, expected in [
            ("ServiceUnavailable", 503, {}, OSError), ("SlowDown", 429, {}, OSError), ("RequestTimeout", 400, {}, OSError),
            ("MethodNotAllowed", 405, {"x-amz-delete-marker": "true"}, ObjectVersionMissing),
            ("NoSuchVersion", 404, {}, ObjectVersionMissing), ("404", 404, {}, ObjectVersionMissing),
            ("AccessDenied", 403, {}, ClientError), ("InvalidRequest", 400, {}, ClientError),
            ("MethodNotAllowed", 405, {}, ClientError),
        ]:
            stub.add_client_error("get_object", code, http_status_code=status, response_meta={"HTTPHeaders": headers})
            if code == "404":
                stub.add_response("head_bucket", {}, {"Bucket": storage.bucket})
            with pytest.raises(expected):
                read()
        stub.add_client_error("get_object", "404", http_status_code=404)
        stub.add_client_error("head_bucket", "NoSuchBucket", http_status_code=404)
        with pytest.raises(ClientError) as missing_bucket:
            read()
        assert missing_bucket.value.response["Error"]["Code"] == "NoSuchBucket"
        truncated = BytesIO(data[:-1])
        stub.add_response("get_object", {"VersionId": version, "ContentLength": len(data),
                                        "Body": StreamingBody(truncated, len(data))})
        with pytest.raises(OSError, match="interrupted"):
            read()
        assert truncated.closed
    assert read() == len(data)
    storage.client.put_object(Bucket=storage.bucket, Key="sample", Body=b"new version")
    assert storage.read_range("sample", version, len(data), 1, 2) == data[1:3]
    with pytest.raises(ValueError, match="outside"):
        storage.read_range("sample", version, len(data), len(data), 1)
    marker = storage.client.delete_object(Bucket=storage.bucket, Key="sample")
    assert marker["DeleteMarker"] is True
    with pytest.raises(ValueError, match="version is missing"):
        storage.exact("sample", marker["VersionId"], 0, hashlib.sha256(b"").hexdigest())
    assert read() == len(data)
    storage.client.delete_object(Bucket=storage.bucket, Key="sample", VersionId=version)
    with pytest.raises(ValueError, match="version is missing"):
        read()


def test_prepared_admission_confirms_exact_retained_version_without_a_body(objects, monkeypatch):
    from local_platform.execution_errors import VersionReadUnavailable
    from botocore.stub import Stubber

    _, storage = objects
    key = "prepared-export"
    version = storage.client.put_object(Bucket=storage.bucket, Key=key, Body=b"qualified")["VersionId"]
    storage.client.put_object(Bucket=storage.bucket, Key=key, Body=b"a different export")
    monkeypatch.setattr(storage.client, "get_object", lambda **kw: pytest.fail("Admission downloaded the export"))
    storage.confirm_version(key, version, 9)
    with pytest.raises(ValueError, match="length differs"):
        storage.confirm_version(key, version, 8)
    with Stubber(storage.client) as stub:
        stub.add_client_error("head_object", "SlowDown", http_status_code=503)
        with pytest.raises(VersionReadUnavailable):
            storage.confirm_version(key, version, 9)
    storage.client.delete_object(Bucket=storage.bucket, Key=key, VersionId=version)
    with pytest.raises(ObjectVersionMissing):
        storage.confirm_version(key, version, 9)


@pytest.mark.parametrize("expired", [False, True])
def test_export_probe_rechecks_its_published_version_after_a_read_error(objects, monkeypatch, expired):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from botocore.stub import Stubber
    from local_platform.cluster_execution.display_probes import DisplayProbes

    storage = objects[1]
    raw = b"fixed reader proof"
    checksum = hashlib.sha256(raw).hexdigest()
    version = storage.client.put_object(Bucket=storage.bucket, Key="reader", Body=raw)["VersionId"]
    profile = SimpleNamespace(sha256="f" * 64)
    config = SimpleNamespace(artifact_backend="s3", immutable_input_identity=lambda _: "immutable")
    probes = DisplayProbes(SimpleNamespace(executor=SimpleNamespace(store=object(), configuration=config,
                           resolve_profile=lambda *_: profile)))
    stamp = "2024-01-01T00:00:00+00:00" if expired else datetime.now(timezone.utc).isoformat()
    row = dict(id="completed", current_attempt_id="original", status="SUCCEEDED", published=True,
               updated_at=stamp, deadline=None, stop_reason=None)
    monkeypatch.setattr(probes, "_latest", lambda *_: row)
    monkeypatch.setattr(probes, "_admit", lambda *_: pytest.fail("storage read elected a new Worker"))
    def published(*_):
        storage.exact("reader", version, len(raw), checksum)
        return {"lerobot_v3": {"available": True}}
    monkeypatch.setattr(probes, "_result", published)
    def observe():
        return probes.observe("export", "dataset.export_capabilities", {}, route="dataset_export", start=True, max_age=300)

    for status, code, explanation in [
        (503, "ServiceUnavailable", "暂时"), (403, "AccessDenied", "权限"), (403, "RequestTimeTooSkewed", "时间"),
        (403, "ExpiredToken", "过期"), (403, "InvalidObjectState", "归档"), (403, "Unknown", "拒绝"),
        (404, "NoSuchBucket", "存储桶"), (400, "InvalidArgument", "请求"), (301, "PermanentRedirect", "端点"),
        (404, "404", "版本"), (400, "AuthorizationHeaderMalformed", "签名"), (400, "InvalidRequest", "请求"),
    ]:
        for _ in range(2):
            with Stubber(storage.client) as stub:
                stub.add_client_error("get_object", code, http_status_code=status)
                if code == "404":
                    stub.add_client_error("head_bucket", "404", http_status_code=404)
                info, result = observe()
                stub.assert_no_pending_responses()
            assert result is None and info["task_id"] == "completed" and info["attempt_id"] == "original"
            assert explanation in info["error"] and not info["checked_at"] and not info["refreshing"]
        info, result = observe()
        assert result["lerobot_v3"]["available"] and info["checked_at"] == stamp

    # Exercise the SDK's client-side parameter check, without making a network request.
    def invalid_version(*_):
        return storage.client.get_object(Bucket=storage.bucket, Key="reader", VersionId=1)

    with monkeypatch.context() as invalid:
        invalid.setattr(probes, "_result", invalid_version)
        for _ in range(2):
            info, result = observe()
            assert result is None and info["task_id"] == "completed" and "参数" in info["error"]
    assert observe()[1]["lerobot_v3"]["available"]

    # Remove credentials only from this fixture's signer. A normal signed read
    # after restoration must recover the same published version.
    with monkeypatch.context() as signer:
        signer.setattr(storage.client._request_signer, "_credentials", None)
        for _ in range(2):
            info, result = observe()
            assert result is None and info["task_id"] == "completed" and info["attempt_id"] == "original"
            assert "凭证" in info["error"] and not info["checked_at"] and not info["refreshing"]
    info, result = observe()
    assert info["task_id"] == "completed" and info["attempt_id"] == "original"
    assert result["lerobot_v3"]["available"] and info["checked_at"] == stamp


@pytest.mark.parametrize("max_age", [None, 300])
@pytest.mark.parametrize("repaired,retired", [(False, "attempt"), (True, "attempt"), (True, "version")])
def test_retired_export_check_is_replaced_once_even_while_fresh(monkeypatch, max_age, repaired, retired):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from local_platform.cluster_execution.display_probes import DisplayProbes
    from local_platform.execution_errors import AttemptFenced

    config = SimpleNamespace(artifact_backend="s3", immutable_input_identity=lambda _: "fixed")
    profile = SimpleNamespace(sha256="a" * 64)
    probes = DisplayProbes(SimpleNamespace(executor=SimpleNamespace(store=object(), configuration=config,
                           resolve_profile=lambda *_: profile)))
    current = dict(id="first", current_attempt_id="sealed", status="SUCCEEDED", published=True,
                   updated_at=datetime.now(timezone.utc).isoformat(), deadline=None, stop_reason=None)
    admissions = []

    def admit(*args):
        admissions.append(args[2])
        current.update(id="replacement", current_attempt_id=None, status="QUEUED", published=False)
        return current

    def observe():
        return probes.observe("export", "dataset.export_capabilities", {}, route="export", start=True, max_age=max_age)

    def read(*_):
        if retired == "version":
            raise ObjectVersionMissing("retired object version")
        raise AttemptFenced("superseded attempt")

    def latest(_, prefix):
        current.setdefault("source_id", prefix + ("repair-" if repaired else "") + "original")
        return current

    monkeypatch.setattr(probes, "_result", read)
    monkeypatch.setattr(probes, "_latest", latest)
    monkeypatch.setattr(probes, "_admit", admit)
    for _ in range(2):
        status, result = observe()
        assert status["task_id"] == "replacement" and status["phase"] == "QUEUED" and result is None
    assert admissions == ["first"]


def test_expired_mutable_export_repair_checks_current_dependencies_without_reading_the_old_result(monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_execution.display_probes import DisplayProbes

    profile = SimpleNamespace(sha256="a" * 64)
    config = SimpleNamespace(artifact_backend="s3", immutable_input_identity=lambda _: None)
    probes = DisplayProbes(SimpleNamespace(executor=SimpleNamespace(store=object(), configuration=config,
                           resolve_profile=lambda *_: profile)))
    admissions = []

    def latest(_, prefix):
        return dict(id="old", source_id=prefix + "repair-previous", status="SUCCEEDED", published=True,
                    updated_at="2024-01-01T00:00:00+00:00", current_attempt_id="old-attempt", deadline=None)

    def admit(_, prefix, seen, *args):
        admissions.append((seen, args[-1]))
        return dict(id="new", source_id=prefix + "new", status="QUEUED", current_attempt_id=None, deadline=None)

    monkeypatch.setattr(probes, "_latest", latest)
    monkeypatch.setattr(probes, "_admit", admit)
    monkeypatch.setattr(probes, "_result", lambda *_: pytest.fail("the expired mutable result was read"))
    info, result = probes.observe("export", "dataset.export_capabilities", {}, route="export", start=True, max_age=300)
    assert admissions == [("old", "repair-")]
    assert info["task_id"] == "new" and info["refreshing"] and result is None


@pytest.mark.parametrize("fixed_identity", ["fixed", None])
def test_repeated_invalid_export_completion_bounds_replacement_across_replicas(controllers, monkeypatch, fixed_identity):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from local_platform.cluster_execution.display_probes import DisplayProbes

    config = SimpleNamespace(artifact_backend="s3", immutable_input_identity=lambda _: fixed_identity)
    profile = SimpleNamespace(sha256="c" * 64, budget=lambda *_: None)
    finished = {}
    tasks_created = []
    valid = set()
    retired = set()

    def replica(controller):
        executor = SimpleNamespace(store=controller.store, configuration=config, resolve_profile=lambda *_: profile)
        probes = DisplayProbes(SimpleNamespace(executor=executor))
        latest = probes._latest

        def read(scope, prefix):
            row = latest(scope, prefix)
            if row and row["id"] in finished:
                return dict(row, status="SUCCEEDED", published=True, updated_at=finished[row["id"]])
            return row

        def accept(scope, source, *_):
            response = tasks.create(controller, source)
            assert response.status_code == 202, response.text
            tasks_created.append(response.json()["id"])

        monkeypatch.setattr(probes, "_latest", read)
        def published(task, *_):
            from local_platform.execution_errors import AttemptFenced
            if task["id"] in retired:
                raise AttemptFenced("superseded verified export check")
            return {"lerobot_v3": {"available": True}} if task["id"] in valid else {}

        monkeypatch.setattr(probes, "_result", published)
        monkeypatch.setattr(probes.runner, "accept_object_task", accept)
        return probes

    def read(probe, *, start=True, refresh=False):
        return probe.observe("test", "dataset.export_capabilities", {}, route="export", start=start, refresh=refresh, max_age=300)

    first, second = map(replica, controllers)
    now = datetime.now(timezone.utc)
    initial = read(first)[0]["task_id"]
    finished[initial] = now.isoformat()
    assert read(second, start=False)[0]["task_id"] == initial
    with ThreadPoolExecutor(max_workers=2) as workers:
        replies = list(workers.map(read, (first, second)))
    replacement = replies[0][0]["task_id"]
    assert replies[1][0]["task_id"] == replacement
    assert tasks_created == [initial, replacement] and replacement != initial
    finished[replacement] = now.isoformat()
    for client in (first, second, first):
        info, result = read(client)
        assert info["task_id"] == replacement and info["error"] and result is None
    assert tasks_created == [initial, replacement]
    finished[replacement] = (now - timedelta(seconds=301)).isoformat()
    assert read(first, start=False)[0]["task_id"] == replacement
    next_id = read(second)[0]["task_id"]
    finished[next_id] = now.isoformat()
    assert read(first)[0]["task_id"] == next_id
    valid.add(next_id)
    info, result = read(first)
    assert info["task_id"] == next_id and result["lerobot_v3"]["available"] is True
    assert tasks_created == [initial, replacement, next_id]
    retired.add(next_id)
    with ThreadPoolExecutor(max_workers=2) as workers:
        replies = list(workers.map(read, (first, second)))
    renewed = replies[0][0]["task_id"]
    assert renewed != next_id and replies[1][0]["task_id"] == renewed
    finished[renewed] = now.isoformat()
    retired.add(renewed)
    # A second missing version from the replacement must not start a Job per poll.
    for client in (first, second):
        info, result = read(client)
        assert info["task_id"] == renewed and info["error"] and result is None
        assert 1 <= info["retry_after_seconds"] <= 300
    manual = read(second, refresh=True)[0]["task_id"]
    assert tasks_created == [initial, replacement, next_id, renewed, manual]


@pytest.mark.parametrize("consumer", ["ready-model", "validation-evidence"])
def test_storage_outage_does_not_invalidate_qualification(objects, tmp_path, monkeypatch, consumer):
    from types import SimpleNamespace
    from botocore.stub import Stubber
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from local_platform.generation.native_validation import read_evidence

    storage = objects[1]
    def unavailable(*_args, **_kwargs):
        storage.exact("fixture", "fixed-version", 0, hashlib.sha256(b"").hexdigest())

    model = {"status": "READY"}
    with Stubber(storage.client) as stub:
        stub.add_client_error("get_object", "ServiceUnavailable", http_status_code=503)
        with pytest.raises(OSError):
            if consumer == "ready-model":
                facade = ClusterModelQualifications(SimpleNamespace(executor=SimpleNamespace(
                    store=SimpleNamespace(directory=tmp_path))))
                monkeypatch.setattr(facade, "_profile", lambda *a, **kw: object())
                monkeypatch.setattr(facade, "binding", unavailable)
                facade.model(SimpleNamespace(_owned=lambda _: model), "fixture", "vla")
            else:
                read_evidence(tmp_path, "fixture", job_id="fixture", domain_files=SimpleNamespace(hydrate=unavailable))
    assert model == {"status": "READY"}


@pytest.mark.parametrize("close", ["discard", "expire"])
def test_two_replicas_renew_closed_content_uploads_without_reusing_tickets(controllers, objects, close):
    from local_platform.cluster_execution.artifact_store.garbage import discard_upload
    from local_platform.cluster_execution.models import AttemptConflict

    first, second = (ArtifactStore(controller.store, objects[1]) for controller in controllers)
    scope = ("default", "enrolled-user")
    data = b"small immutable input"
    plan = [info("scene", data)]
    original = first.open_upload(*scope, "one-request", plan)
    old_args = (original["upload_id"], *scope, "scene")
    old_key = first.file(*old_args)[0]["object_key"]
    if close == "discard":
        discard_upload(second, *old_args[:3])
    else:
        with first._transaction():
            first.db.execute("UPDATE artifact_uploads SET expires_at=clock_timestamp() WHERE id=%s", (old_args[0],))
    with pytest.raises(AttemptConflict, match="IDEMPOTENCY_CONFLICT"):
        second.open_upload(*scope, "one-request", [])

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda store: store.open_upload(*scope, "one-request", plan), (first, second)))
    assert replies[0] == replies[1]
    current = replies[0]
    assert current["upload_id"] != original["upload_id"]
    series, revision = parse_ref(original["ref"], scope[0])
    assert parse_ref(current["ref"], scope[0]) == (series, revision + 1)
    args = (current["upload_id"], *scope, "scene")
    assert second.file(*args)[0]["object_key"] != old_key
    with pytest.raises(AttemptConflict, match="UPLOAD_CLOSED_OR_EXPIRED"):
        first.file(*old_args)

    with httpx.Client(trust_env=False) as client:
        transfer = client.put(Transfers(second).ticket(*args)["url"], content=data)
        transfer.raise_for_status()
        first.confirm(*args, transfer.headers["x-amz-version-id"])
    first.seal(*args[:3])
    replay = second.open_upload(*scope, "one-request", plan)
    assert replay["state"] == "COMMITTED" and replay["ref"] == current["ref"]
    assert second.resolve(scope[0], current["ref"])["files"][0]["sha256"] == plan[0]["sha256"]
    with pytest.raises(KeyError):
        second.resolve(scope[0], original["ref"])


def test_two_api_replicas_resolve_only_exact_sealed_versions(
    objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch
):
    from local_platform.app.split_api import create_api
    from local_platform.persistence.postgres import connect

    file, storage = objects
    activate(postgres_credentials[0], empty=True)
    token = secrets.token_hex(32)
    _, config = split.split_config(base_rig, tmp_path)
    for k, v in {
        "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
        "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": file,
        "SIM_PLATFORM_AUTH_TOKEN": token,
        "SIM_PLATFORM_CLUSTER_CONFIG": config,
        "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1",
    }.items():
        monkeypatch.setenv(k, str(v))
    auth = {"Authorization": "Bearer " + token}
    data = b"verified-original"
    with ExitStack() as stack, httpx.Client(trust_env=False) as http:
        clients = []
        for i in range(2):
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / ("api-" + str(i))))
            clients.append(stack.enter_context(TestClient(create_api(), headers=auth)))
        a, b = clients
        key = {"Idempotency-Key": "same-upload"}
        body = {"schema_version": 1, "files": [info("folder/result.txt", data)]}
        r = a.post("/api/v2/artifact-uploads", headers=key, json=body)
        assert r.status_code == 201, r.text
        item = r.json()
        assert b.post("/api/v2/artifact-uploads", headers=key, json=body).json() == item
        assert b.post("/api/v2/artifact-uploads", headers=key, json={**body, "files": []}).status_code == 409
        artifact, revision = parse_ref(item["ref"], "default")
        route = f"/api/v2/artifacts/{artifact}/revisions/{revision}"
        upload = "/api/v2/artifact-uploads/" + item["upload_id"]
        assert b.get(route).status_code == 404
        assert a.post(upload + "/seal").status_code == 409
        first = a.post(upload + "/ticket", json={"path": "folder/result.txt"}).json()
        result = http.put(first["url"], content=data)
        assert result.is_success
        version = result.headers["x-amz-version-id"]
        assert b.post(upload + "/confirm", json={"path": "folder/result.txt", "version_id": version}).status_code == 200
        assert b.get(route).status_code == 404
        # Replaying a still-valid ticket writes another version at the same key.
        changed = http.put(first["url"], content=b"x" * len(data))
        assert changed.is_success and changed.headers["x-amz-version-id"] != version
        assert b.post(upload + "/seal").json()["state"] == "COMMITTED"
        manifest = a.get(route).json()
        assert manifest["files"][0]["version_id"] == version
        download = b.get(route + "/download", params={"path": "folder/result.txt"}, follow_redirects=False)
        assert download.status_code == 307 and http.get(download.headers["location"]).content == data
        assert b.post(upload + "/discard").status_code == 409
        assert a.get(route + "/download", params={"path": "undeclared"}).status_code == 404
        with connect(postgres_credentials[0]) as db:
            assert db.execute("SELECT count(*) FROM artifact_revisions").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["throttled", "denied", "no-reply", "lost-ack", "ambiguous", "concurrent"])
def test_multipart_creation_distinguishes_rejection_from_lost_reply(objects, controllers, monkeypatch, fault):
    from botocore.exceptions import ClientError, ConnectionClosedError
    from local_platform.cluster_execution.models import AttemptConflict

    _, storage = objects
    first = ArtifactStore(controllers[0].store, storage)
    other = ArtifactStore(controllers[1].store, storage)
    req = first.open_upload("default", "team", "creation", [info("file", b"x" * (8 * MIB + 1))])
    args = (req["upload_id"], "default", "team", "file")
    key = first.file(*args)[0]["object_key"]
    create = storage.client.create_multipart_upload
    attempts = []

    def interrupt(**kwargs):
        attempts.append(kwargs["Key"])
        if fault in {"lost-ack", "ambiguous", "concurrent"}:
            create(**kwargs)
            if fault == "ambiguous":
                create(**kwargs)
            if fault == "concurrent":
                # Another controller has already bound the only extant server session.
                assert Transfers(other).ticket(*args, part=1)["method"] == "PUT"
        if fault in {"no-reply", "lost-ack", "ambiguous"}:
            raise ConnectionClosedError(endpoint_url="isolated-test")
        status, code = (429, "TooManyRequests") if fault == "throttled" else (403, "AccessDenied")
        raise ClientError({"Error": {"Code": code}, "ResponseMetadata": {
            "HTTPStatusCode": status, "RetryAttempts": 0}}, "CreateMultipartUpload")

    def issue():
        return Transfers(other).ticket(*args, part=1)

    with monkeypatch.context() as ctx:
        ctx.setattr(storage.client, "create_multipart_upload", interrupt)
        if fault in {"no-reply", "ambiguous"}:
            with pytest.raises(AttemptConflict, match="MULTIPART_CREATION_UNCONFIRMED"):
                Transfers(first).ticket(*args, part=1)
            with pytest.raises(AttemptConflict, match="MULTIPART_CREATION_UNCONFIRMED"):
                issue()
            assert first.file(*args)[0]["multipart_state"] == "CREATING"
            assert attempts == [key]
            return
        if fault == "lost-ack":
            assert Transfers(first).ticket(*args, part=1)["method"] == "PUT"
        else:
            with pytest.raises(ClientError):
                Transfers(first).ticket(*args, part=1)
    assert attempts == [key]
    expected = "NONE" if fault in {"throttled", "denied"} else "OPEN"
    assert first.file(*args)[0]["multipart_state"] == expected
    assert issue()["method"] == "PUT"
    row = first.file(*args)[0]
    assert row["multipart_state"] == "OPEN" and row["version_id"] is None
    assert storage.multipart(key) == [row["multipart_id"]]


def test_multipart_resume_rechecks_all_bytes_and_conditional_revision(objects, controllers, tmp_path):
    _, storage = objects
    store = ArtifactStore(controllers[0].store, storage)
    other = ArtifactStore(controllers[1].store, storage)
    transfers = Transfers(store)
    data = b"a" * (8 * MIB) + b"last"
    path = "samples/large.bin"
    req = store.open_upload("default", "team", "large", [info(path, data)])
    args = (req["upload_id"], "default", "team", path)
    with httpx.Client(trust_env=False) as http:
        for number, body in [(1, data[: 8 * MIB]), (2, data[8 * MIB :])]:
            result = http.put(transfers.ticket(*args, part=number)["url"], content=body)
            assert result.is_success
            seen = Transfers(other).progress(*args)["parts"]
            assert [p["part"] for p in seen] == list(range(1, number + 1))
        receipt = Transfers(other).complete(*args)
        assert transfers.complete(*args) == receipt and receipt["version_id"] != "null"
    assert other.seal(*args[:3])["state"] == "COMMITTED"
    dest = tmp_path / "fresh-cache"
    assert (materialize(other, "default", req["ref"], dest) / path).read_bytes() == data
    (dest / path).write_bytes(b"damaged")
    with pytest.raises(ValueError, match="differs"):
        materialize(store, "default", req["ref"], dest)
    assert (materialize(store, "default", req["ref"], tmp_path / "second-cache") / path).read_bytes() == data
    newer = import_files(
        store, "default", "team", "revision-two", {"notes": b"two"}, metadata={"kind": "test"}, previous_ref=req["ref"]
    )
    assert (
        newer["ref"].endswith("@2")
        and store.resolve("default", req["ref"])["files"][0]["sha256"] == info(path, data)["sha256"]
    )
    from local_platform.cluster_execution.models import AttemptConflict

    with pytest.raises(AttemptConflict, match="REVISION_CONFLICT"):
        store.open_upload("default", "team", "stale", [], previous_ref=req["ref"])
    with pytest.raises(ValueError):
        store.resolve("other", req["ref"])


def test_wrong_bytes_cannot_seal_and_exact_version_gc_preserves_publication(objects, controllers):
    from local_platform.cluster_execution.artifact_store.garbage import collect_garbage, discard_upload

    _, storage = objects
    store = ArtifactStore(controllers[0].store, storage)
    keep = import_files(store, "default", "team", "keep", {"file": b"good"}, metadata={})
    manifest = store.resolve("default", keep["ref"])
    row = manifest["files"][0]
    newer = storage.client.put_object(Bucket=storage.bucket, Key=row["object_key"], Body=b"evil")["VersionId"]
    pending = store.open_upload("default", "team", "bad", [info("file", b"good")])
    args = (pending["upload_id"], "default", "team", "file")
    with httpx.Client(trust_env=False) as client:
        result = client.put(Transfers(store).ticket(*args)["url"], content=b"evil")
        store.confirm(*args, result.headers["x-amz-version-id"])
    with pytest.raises(ValueError, match="checksum"):
        store.seal(*args[:3])
    with pytest.raises(KeyError):
        store.resolve("default", pending["ref"])
    discard_upload(store, *args[:3])
    with store._transaction():
        store.db.execute("UPDATE artifact_uploads SET expires_at=clock_timestamp()")
    evidence = collect_garbage(store)
    assert evidence["versions_removed"] == 2
    assert newer not in storage.versions(row["object_key"])
    assert storage.exact(row["object_key"], row["version_id"], 4, row["sha256"]) == 4
    assert collect_garbage(store)["versions_removed"] == 0


@pytest.mark.parametrize("after_commit", [False, True])
def test_multipart_completion_recovers_same_upload_on_lost_transport(objects, controllers, monkeypatch, after_commit):
    from botocore.exceptions import ConnectionClosedError
    from local_platform.cluster_execution.models import AttemptConflict

    _, storage = objects
    first = ArtifactStore(controllers[0].store, storage)
    standby = Transfers(ArtifactStore(controllers[1].store, storage))
    blob = b"x" * (8 * MIB) + b"tail"
    opened = first.open_upload("default", "team", "lost", [info("file", blob)])
    args = (opened["upload_id"], "default", "team", "file")
    first_transfers = Transfers(first)
    with httpx.Client(trust_env=False) as http:
        for num, data in enumerate((blob[:-4], blob[-4:]), 1):
            ticket = first_transfers.ticket(*args, part=num)
            assert http.put(ticket["url"], content=data).is_success
    with pytest.raises(AttemptConflict, match="MULTIPART_COMPLETION_REQUIRED"):
        first.confirm(*args, "untrusted-version")
    real_complete = storage.client.complete_multipart_upload
    observed = []

    def lose_reply(**kwargs):
        observed.append(kwargs["UploadId"])
        if after_commit:
            real_complete(**kwargs)
        raise ConnectionClosedError(endpoint_url="isolated-fixture")

    with monkeypatch.context() as ctx:
        ctx.setattr(storage.client, "complete_multipart_upload", lose_reply)
        if after_commit:
            assert first_transfers.complete(*args)["version_id"]
        else:
            with pytest.raises(AttemptConflict, match="COMPLETION_UNCONFIRMED"):
                first_transfers.complete(*args)
    with first._transaction(read=True):
        row = first._file(opened["upload_id"], "file")
    assert observed == [row["multipart_id"]]
    recovered = standby.complete(*args)
    assert recovered == first_transfers.complete(*args)
    assert storage.versions(row["object_key"]) == [recovered["version_id"]]
    assert first.seal(*args[:3])["state"] == "COMMITTED"
    assert storage.exact(row["object_key"], recovered["version_id"], len(blob), info("file", blob)["sha256"]) == len(
        blob
    )


def test_historical_paths_read_back_exact_bytes_without_changing_qualification(
    objects, postgres_credentials, tmp_path, controllers, monkeypatch
):
    from local_platform.migration import artifacts as migration
    from local_platform.migration.object_recovery import frozen_revisions
    from local_platform.migration.reverse import freeze_target
    from local_platform.persistence.postgres import connect
    from local_platform.migration.artifacts import historical_reference, import_snapshot, verify_snapshot
    from local_platform.migration import importer
    from local_platform.migration.files import object_path
    from local_platform.migration.snapshot import capture
    from local_platform.runs.repository import Store

    _, storage = objects
    store = ArtifactStore(controllers[0].store, storage)
    root, vault = tmp_path / "historical", tmp_path / "offline"
    Store(root).db.close()
    data = b'{"qualification_digest":"retained-fixture","source":"/historical/runtime"}'
    paths = ["cluster-model-qualifications/past/record.json", "runs/run-old/result.json"]
    for name in paths:
        (root / name).parent.mkdir(parents=True)
        (root / name).write_bytes(data)
    snapshot = capture(root, vault)
    with pytest.raises(ValueError, match="verified migration"):
        import_snapshot(store, vault)
    importer.import_snapshot(postgres_credentials[0], vault)
    from local_platform.migration.materialize import materialize as hydrate
    files = tmp_path / "bound-controller"
    hydrate(vault, files)
    importer.activate(postgres_credentials[0], source_id=snapshot["source_id"], source=root, vault=vault, current_files=files)
    with pytest.raises(ValueError, match="mapping"):
        verify_snapshot(store, vault)
    upload = migration._import_object

    def interrupted(*args):
        upload(*args)
        raise OSError("lost first path")

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_import_object", interrupted)
        with pytest.raises(OSError, match="lost first path"):
            import_snapshot(store, vault)
    with connect(postgres_credentials[0]) as db, db.transaction():
        with pytest.raises(ValueError, match="historical mapping"):
            frozen_revisions(db)
    with pytest.raises(ValueError, match="historical mapping"):
        freeze_target(postgres_credentials[0], files)
    with connect(postgres_credentials[0]) as db:
        assert db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone() == ("ACTIVE",)
    recorded = import_snapshot(store, vault)
    assert recorded == import_snapshot(store, vault)
    with connect(postgres_credentials[0]) as db, db.transaction():
        assert len(frozen_revisions(db)) == 1
    checked = verify_snapshot(store, vault)
    assert checked["versions"] == 1 and checked["content_bytes_read"] == len(data)
    assert checked["files"] == 2 and checked["bytes"] == 2 * len(data)
    light = verify_snapshot(store, vault, versions_only=True)
    assert light["content_bytes_read"] == 0 and checked["bindings_sha256"] == light["bindings_sha256"]
    assert recorded["files"] == 2 and recorded["bytes"] == 2 * len(data)
    refs = [historical_reference(store, "default", recorded["source_id"], n) for n in paths]
    assert refs[0] == refs[1]
    manifest = store.resolve("default", refs[0]["ref"])
    assert manifest["provenance_kind"] == "IMPORT" and manifest["provenance"]["source_id"] == snapshot["source_id"]
    assert (
        materialize(store, "default", refs[0]["ref"], tmp_path / "empty-cache") / refs[0]["file"]
    ).read_bytes() == data
    with store._transaction(read=True):
        assert store.db.execute("SELECT count(*) FROM historical_artifact_refs").fetchone()[0] == 2
        assert store.db.execute("SELECT count(*) FROM artifact_revisions").fetchone()[0] == 1
    freeze_target(postgres_credentials[0], files)
    with connect(postgres_credentials[0]) as db:
        assert db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone() == ("FROZEN",)
    object_path(vault, refs[0]["sha256"]).write_bytes(b"different")
    with pytest.raises(ValueError, match="differs"):
        import_snapshot(store, vault)
    assert all((root / n).read_bytes() == data for n in paths)
    # A newer version under the same key cannot repair a lost historical version.
    selected = manifest["files"][0]
    storage.client.put_object(Bucket=storage.bucket, Key=selected["object_key"], Body=data)
    storage.client.delete_object(Bucket=storage.bucket, Key=selected["object_key"], VersionId=selected["version_id"])
    for light_only in (True, False):
        with pytest.raises(ObjectVersionMissing):
            verify_snapshot(store, vault, versions_only=light_only)


def test_reverse_checks_the_original_native_receipt_after_object_import(
    objects, postgres_credentials, controllers, tmp_path
):
    from local_platform.migration import artifacts, importer
    from local_platform.migration.materialize import materialize as hydrate
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.runs.repository import Store

    db = postgres_credentials[0]
    source, vault, files, restored = (tmp_path / name for name in ("prior", "vault", "active", "reversed"))
    Store(source).db.close()
    record = Path("generation/native-validation-records/first.json")
    pointer = Path("generation/native-validations/recipe.json")
    ledger = Path("generation/outputs/first/candidates.json")
    original = b'{"job_id":"first","accepted_episodes":1}'
    candidates = b'[{"index":0,"status":"accepted","candidate_id":"candidate-000000"}]'
    for path, payload in ((record, original), (pointer, b'{"job_id":"first"}'), (ledger, candidates)):
        (source / path).parent.mkdir(parents=True)
        (source / path).write_bytes(payload)
    saved = capture(source, vault)
    importer.import_snapshot(db, vault)
    hydrate(vault, files)
    importer.activate(db, source_id=saved["source_id"], source=source, vault=vault, current_files=files)
    store = ArtifactStore(controllers[0].store, objects[1])
    artifacts.import_snapshot(store, vault)
    selected = artifacts.historical_reference(store, "default", saved["source_id"], str(record))
    assert selected["sha256"] == hashlib.sha256(original).hexdigest()
    # Latest recipe pointers can advance without replacing a per-job proof.
    later = record.with_name("second.json")
    (files / later).write_bytes(b'{"job_id":"second","accepted_episodes":2}')
    (files / pointer).write_bytes(b'{"job_id":"second"}')
    freeze_target(db, files)
    (files / record).write_bytes(original.replace(b":1", b":9"))
    with pytest.raises(ValueError, match="retained"):
        reverse(db, vault, files, restored)
    assert not restored.exists() and not list(tmp_path.glob(".domain-restore-*"))
    (files / record).write_bytes(original)
    (files / ledger).write_bytes(b"[]")
    with pytest.raises(ValueError, match="retained artifact.*candidates.json"):
        reverse(db, vault, files, restored)
    assert not restored.exists()
    (files / ledger).write_bytes(candidates)
    reverse(db, vault, files, restored)
    assert (restored / ledger).read_bytes() == candidates
    assert (restored / record).read_bytes() == (source / record).read_bytes() == original
    for path in (pointer, later):
        assert (restored / path).read_bytes() == (files / path).read_bytes()


def test_reverse_checks_retained_run_and_blob_without_reviving_a_deleted_run(
    objects, postgres_credentials, controllers, tmp_path, monkeypatch
):
    from local_platform.migration import artifacts, importer
    from local_platform.migration.materialize import materialize as hydrate
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.resource_files.service import ResourceFileService
    from local_platform.resources.service import ResourceService
    from local_platform.runs.repository import Store
    from tests.resources.test_resource_byte_gc import save

    db = postgres_credentials[0]
    source, vault, files, restored = (tmp_path / name for name in ("prior", "vault", "active", "reversed"))
    runs = Store(source)
    with closing(runs.db):
        kept, deleted = [runs.create({}, {}, None)[0]["id"] for _ in range(2)]
        for run in (kept, deleted):
            runs.update(run, status="succeeded")
            folder = source / "runs" / run
            folder.mkdir(parents=True)
            (folder / "result.json").write_bytes(b'{"score":1}')
    with closing(ResourceService(source)) as resources:
        resource = save(resources, ResourceFileService(resources, source))
        declaration, = resource["data"]["files"]
        blob = Path("resources/blobs") / declaration["sha256"]
    saved = capture(source, vault)
    importer.import_snapshot(db, vault)
    hydrate(vault, files)
    importer.activate(db, source_id=saved["source_id"], source=source, vault=vault, current_files=files)
    store = ArtifactStore(controllers[0].store, objects[1])
    artifacts.import_snapshot(store, vault)
    # A peer handles deletion. The control volume still has both copies of the same object.
    with monkeypatch.context() as peer:
        peer.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
        replica = Store(tmp_path / "peer")
        with closing(replica.db):
            replica.delete(deleted)
    freeze_target(db, files)
    result = Path("runs") / kept / "result.json"
    for path in (result, blob):
        (files / path).unlink()
        with pytest.raises(ValueError, match="Missing retained artifact"):
            reverse(db, vault, files, restored)
        assert not restored.exists()
        (files / path).write_bytes((source / path).read_bytes())
    reverse(db, vault, files, restored)
    assert (files / "runs" / deleted / "result.json").is_file()
    assert not (restored / "runs" / deleted).exists()
    assert (restored / result).read_bytes() == (source / result).read_bytes()
    recovered = Store(restored)
    with closing(recovered.db), closing(ResourceService(restored)) as resources:
        assert [r["id"] for r in recovered.list()] == [kept]
        with ResourceFileService(resources, restored).open_verified(declaration) as stream:
            assert stream.read() == (source / blob).read_bytes()


def test_cold_replica_reads_exact_model_proof_and_requires_live_qualification(
        objects, postgres_credentials, tmp_path, controllers, monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_execution.models import AttemptFenced
    from local_platform.migration import artifacts, importer
    from local_platform.migration.snapshot import capture
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from local_platform.runs.repository import Store
    from tests.cluster_execution.test_model_qualification import proof_for

    root, snapshot = tmp_path / "prior-site", tmp_path / "offline-proof"
    Store(root).db.close()
    input_file = tmp_path / "synthetic-input"
    input_file.write_bytes(b"fixture")
    proof = proof_for(input_file)
    name = Path("models") / proof["model_id"] / "cluster-qualification.json"
    (root / name).parent.mkdir(parents=True)
    encoded = json.dumps(proof).encode()
    (root / name).write_bytes(encoded)
    saved = capture(root, snapshot)
    importer.import_snapshot(postgres_credentials[0], snapshot)
    from local_platform.migration.materialize import materialize as hydrate
    files = tmp_path / "bound-controller"
    hydrate(snapshot, files)
    importer.activate(postgres_credentials[0], source_id=saved["source_id"], source=root, vault=snapshot, current_files=files)
    artifacts.import_snapshot(ArtifactStore(controllers[0].store, objects[1]), snapshot)
    store = controllers[1].store
    facade = ClusterModelQualifications(SimpleNamespace(executor=SimpleNamespace(store=store,
        configuration=SimpleNamespace(artifact_backend="s3"), artifacts=ArtifactStore(store, objects[1]))))
    local = store.directory / name
    assert not local.exists()
    profile = SimpleNamespace(sha256=proof["profile_sha256"], image=proof["image_digest"])
    with pytest.raises(AttemptFenced, match="no registered real qualification"):
        facade.binding(proof["model_id"], profile)
    assert local.read_bytes() == encoded
    local.write_bytes(b"stale replica copy")
    with pytest.raises(AttemptFenced, match="no registered real qualification"):
        facade.binding(proof["model_id"], profile)
    assert local.read_bytes() == encoded

    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.persistence.freeze import claim_application_root
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    claim_application_root(files).close()
    freeze_target(postgres_credentials[0], files)
    out = tmp_path / "recovered"
    (files / name).write_bytes(b"x" * len(encoded))
    with pytest.raises(ValueError, match="retained artifact"):
        reverse(postgres_credentials[0], snapshot, files, out)
    assert not out.exists()
    (files / name).write_bytes(local.read_bytes())
    reverse(postgres_credentials[0], snapshot, files, out)
    assert (out / name).read_bytes() == encoded


def test_historical_native_manifest_rechecks_only_its_exact_member(objects, controllers, tmp_path, monkeypatch, request):
    from types import SimpleNamespace
    from botocore.stub import Stubber
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA, canonical, digest
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    from local_platform.cluster_execution.store import AttemptStore
    from local_platform.execution_errors import AttemptFenced, VersionReadUnavailable
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from tests.cluster_execution.sealed_result import sealed_probe_result
    from tests.cluster_execution.test_model_qualification import proof_for, recorded_attempt

    storage = objects[1]
    repo = ArtifactStore(controllers[0].store, storage)
    source = tmp_path / "synthetic"
    source.write_bytes(b"bounded fixture")
    proof = proof_for(source)
    document = {"version": 2, "family": "robotwin"}
    model = dict(proof["model"], manifest_sha256=digest(document))
    proof.update(model=model)
    proof["qualification_sha256"] = digest({k: v for k, v in proof.items() if k != "qualification_sha256"})
    member = "qualification/models/" + model["id"] + "/robotwin-request.json"
    config = SimpleNamespace(artifact_backend="s3", controller_output_root=tmp_path / "staged", output_root="/outputs")
    def produce(attempt):
        fields = {"status": "succeeded", "cleanup_complete": True, "qualification": proof}
        result = sealed_probe_result(config, attempt, output_files={member: document, "attempt-result.json": fields})
        folder = next(config.controller_output_root.rglob("artifact-manifest.json")).parent
        sources = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*") if p.is_file()}
        ref = import_files(repo, "default", "fixture", "output", sources, metadata={})["ref"]
        return dict(result, artifact_ref=ref, artifact_manifest_sha256=repo.resolve("default", ref)["sha256"])

    store = AttemptStore(tmp_path / "qualification-ledger")
    request.addfinalizer(store.close)
    original = recorded_attempt(store, proof, payload={"schema": OBJECT_SCHEMA, "invocation": {"model_id": model["id"]}},
                                result=produce)
    store.record_qualification(original["attempt_id"], proof)
    def replica(controller):
        return ClusterModelQualifications(SimpleNamespace(executor=SimpleNamespace(store=store,
            configuration=config, reads_published_only=True, artifacts=ArtifactStore(controller.store, storage))))

    warm, cold = map(replica, controllers)
    full_reads = []
    verify = RemoteWorkerRunner.verify
    def count(runner, *args, **kwargs):
        full_reads.append(True)
        return verify(runner, *args, **kwargs)
    monkeypatch.setattr(RemoteWorkerRunner, "verify", count)
    from local_platform.execution_errors import ReplicaCacheStateError
    def cache_unavailable(*_args, **_kwargs):
        raise ReplicaCacheStateError("local replica unavailable")
    with monkeypatch.context() as local:
        local.setattr(RemoteWorkerRunner, "verify", cache_unavailable)
        with pytest.raises(ReplicaCacheStateError):
            cold.retained_native_manifest(model, proof)
    assert warm.retained_native_manifest(model, proof) == canonical(document)
    result = store.get(original["attempt_id"])["result"]
    fixed = repo.resolve("default", result["artifact_ref"])
    selected = next(f for f in fixed["files"] if f["path"] == member)
    fetched = []
    get = storage.client.get_object
    def tracked(**kw):
        fetched.append((kw["Key"], kw["VersionId"]))
        return get(**kw)
    monkeypatch.setattr(storage.client, "get_object", tracked)
    assert warm.retained_native_manifest(model, proof) == canonical(document)
    assert fetched == [(selected["object_key"], selected["version_id"])] and len(full_reads) == 1
    for facade in (warm, cold):
        with Stubber(storage.client) as stub:
            stub.add_client_error("get_object", "ServiceUnavailable", http_status_code=503)
            with pytest.raises(VersionReadUnavailable):
                facade.retained_native_manifest(model, proof)
        assert facade.retained_native_manifest(model, proof) == canonical(document)
    storage.client.delete_object(Bucket=storage.bucket, Key=selected["object_key"], VersionId=selected["version_id"])
    for facade in (warm, replica(controllers[1])):
        with pytest.raises(AttemptFenced):
            facade.retained_native_manifest(model, proof)


def test_new_user_upload_prevents_lossy_sqlite_reverse(
    objects, controllers, postgres_credentials, tmp_path, monkeypatch
):
    from local_platform.migration import importer
    from local_platform.migration.materialize import materialize as hydrate
    from local_platform.migration.reverse import freeze_target, reverse
    from local_platform.migration.snapshot import capture
    from local_platform.persistence.freeze import claim_application_root
    from local_platform.runs.repository import Store

    root, vault, files, destination = (tmp_path / n for n in ("legacy", "offline", "cutover", "reversed"))
    Store(root).db.close()
    record = capture(root, vault)
    importer.import_snapshot(postgres_credentials[0], vault)
    hydrate(vault, files)
    importer.activate(postgres_credentials[0], source_id=record["source_id"], source=root, vault=vault, current_files=files)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    with claim_application_root(files):
        store = ArtifactStore(controllers[0].store, objects[1])
        owned = import_files(
            store, "default", "team", "post-cutover", {"new.json": b"{}"}, metadata={}, kind="USER_UPLOAD"
        )
    freeze_target(postgres_credentials[0], files)
    with pytest.raises(ValueError, match="exact object versions"):
        reverse(postgres_credentials[0], vault, files, destination)
    assert not destination.exists()
    assert store.resolve("default", owned["ref"])["files"][0]["sha256"] == info("new.json", b"{}")["sha256"]
