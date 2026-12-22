"""Original business HTTP contracts on two API replicas with distinct disposable filesystems."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from pathlib import Path
import json
import secrets
import os
import socket
import subprocess
import sys
from threading import Event
import time

import httpx

from fastapi.testclient import TestClient
import pytest

from local_platform.app.split_api import create_api
from local_platform.migration.importer import activate
from tests.control_plane import test_postgres_artifacts as storage
from tests.control_plane import test_postgres_split as split
from tests.evaluation import test_evaluation_comparison as comparison
from tests.evaluation.test_protocol_plans import selection

objects = storage.objects
api_db = split.api_db
base_rig = split.base_rig
historical_ledger = comparison.saved


@pytest.fixture
def public_environment(objects, api_db, postgres_credentials, base_rig, tmp_path, monkeypatch):
    activate(postgres_credentials[0], empty=True)
    return configure_public(objects, api_db, base_rig, tmp_path, monkeypatch)


def configure_public(objects, api_db, base_rig, tmp_path, monkeypatch):
    base, path = split.split_config(base_rig, tmp_path)
    config = replace(base, artifact_backend="s3", volumes=(), controller_input_root=None, controller_output_root=None)
    doc = asdict(config)
    doc.update(schema="sim-platform-cluster.v1", profiles=list(doc["profiles"].values()))
    path.write_text(json.dumps(doc))
    token = secrets.token_hex(32)
    for key, value in {
        "SIM_PLATFORM_DATABASE_CREDENTIAL_FILE": api_db[0],
        "SIM_PLATFORM_DOMAIN_BACKEND": "postgresql",
        "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE": objects[0],
        "SIM_PLATFORM_ARTIFACT_ALLOW_HTTP": "1",
        "SIM_PLATFORM_CLUSTER_CONFIG": path,
        "SIM_PLATFORM_AUTH_TOKEN": token,
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", raising=False)
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def public_replicas(public_environment, tmp_path, monkeypatch):
    with ExitStack() as stack:
        replicas = []
        for instance in ("api-a", "api-b"):
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / instance))
            replicas.append(stack.enter_context(TestClient(create_api(), headers=public_environment)))
        yield replicas


def test_concurrent_frozen_plan_replays_across_public_replicas(public_replicas, tmp_path):
    from psycopg.errors import InsufficientPrivilege

    a, b = public_replicas
    route = "/api/protocol-plans"
    request = {"name": "跨副本评测", "selection": selection()}
    key = {"Idempotency-Key": "frozen-plan"}
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda api: api.post(route, headers=key, json=request), (a, b)))
    assert [r.status_code for r in responses] == [201, 201], [r.text for r in responses]
    frozen = responses[0].json()
    assert responses[1].json() == frozen
    assert b.get(route + "/" + frozen["id"]).json() == frozen
    assert a.post(route, headers=key, json={**request, "name": "other"}).status_code == 409
    assert a.get(route).json()["total"] == 1
    schema = b.get("/openapi.json").json()["paths"]
    assert route in schema and "/api/v2/tasks" in schema
    snapshot = b.get("/api/execution-capacity").json()
    assert snapshot["budget_scope"] == "cluster_queue" and snapshot["waiting_count"] == 0
    assert b.app.state.manager.thread is None and b.app.state.generation_batches.ownership is None
    for name in ("api-a", "api-b"):
        assert not list((tmp_path / name).rglob("*.sqlite3"))
        assert not list((tmp_path / name).rglob("*.owner.lock"))
    for query in ("UPDATE execution_pools SET active_capacity=2", "DELETE FROM publications",
                  "UPDATE remote_model_qualifications SET model_id=model_id"):
        with pytest.raises(InsufficientPrivilege):
            b.app.state.protocol.store.db.execute(query)


def test_runtime_display_request_survives_replica_changes_and_coalesces(public_environment, tmp_path, monkeypatch):
    path = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    config = json.loads(path.read_bytes())
    profile = config["profiles"][0]
    profile["handlers"] = sorted(set(profile["handlers"]) | {"runtime.probe"})
    config["routes"]["runtime_inspection"] = profile["id"]
    path.write_text(json.dumps(config))

    def replica(name):
        monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / name))
        return TestClient(create_api(), headers=public_environment)

    with replica("first") as first, replica("second") as second:
        assert first.get("/api/system").json()["runtime_inspection"]["state"] == "unchecked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda api: api.get("/api/system?refresh=true"), (first, second)))
        assert [r.status_code for r in responses] == [202, 202], [r.text for r in responses]
        queued = responses[0].json()["runtime_inspection"]
        assert queued == responses[1].json()["runtime_inspection"]
        assert queued["phase"] == "QUEUED" and queued["refreshing"] and queued["deadline_at"]
        assert queued["checked_at"] is None and queued["attempt_id"] is None
        task = queued["task_id"]
        store = first.app.state.protocol.store
        with store.unit_of_work(read_only=True):
            assert store.db.execute("SELECT count(*) FROM tasks WHERE scope='runtime_inspection'").fetchone()[0] == 1
    with replica("restarted") as restarted:
        assert restarted.get("/api/system").json()["runtime_inspection"] == queued
        revision = restarted.get(f"/api/v2/tasks/{task}").json()["revision"]
        cancelled_command = restarted.post(f"/api/v2/tasks/{task}/cancel", json={"expected_revision": revision},
                                           headers={"Idempotency-Key": "cancel-display"})
        assert cancelled_command.status_code == 202, cancelled_command.text
        cancelled = restarted.get("/api/system").json()["runtime_inspection"]
        assert cancelled["phase"] == "CANCELLED" and cancelled["error"] and not cancelled["refreshing"]
        retried = restarted.get("/api/system?refresh=true")
        assert retried.status_code == 202 and retried.json()["runtime_inspection"]["task_id"] != task


def test_public_external_validation_queues_once_and_pages_across_replicas(public_replicas, postgres_credentials):
    from local_platform.persistence.postgres import connect
    from tests.models.test_model_entry import descriptor

    first, second = public_replicas
    registry = "/api/model-registry"
    family = first.post(registry + "/families", json={"name": "External queue test"}).json()
    version = first.post(f"{registry}/families/{family['id']}/versions", json={
        "name": "v1", "descriptor": descriptor(), "expected_revision": 1}).json()
    version_route = f"{registry}/versions/{version['id']}"
    deployment = first.post(version_route + "/deployments", json={"endpoint_url": "http://127.0.0.1:8100",
        "auth_env_var": "SYNTHETIC_PROVIDER_TOKEN", "expected_revision": 0}).json()
    request = {"deployment_id": deployment["id"]}
    key = {"Idempotency-Key": "shared-external-validation"}

    queued = first.post(version_route + "/validate", json=request, headers=key)
    assert queued.status_code == 202, queued.text
    assert queued.json()["status"] == "QUEUED"
    assert second.post(version_route + "/validate", json=request, headers=key).json() == queued.json()
    job_id = queued.json()["id"]
    history = "/api/external-model-validations"
    assert second.get(history, params={"version_id": version["id"]}).json()["items"] == [queued.json()]
    assert second.get(history, params={"version_id": version["id"], "page": 2**62}).json() == {
        "items": [], "total": 1, "pages": 1, "page": 2**62, "page_size": 20}
    work = second.get("/api/v2/business-work/external-validation/" + job_id).json()["rounds"]
    assert len(work) == 1 and work[0]["state"] == "QUEUED" and work[0]["tasks"] == []
    assert first.post(f"{history}/{job_id}/cancel").json()["status"] == "CANCELLED"
    assert second.get(f"{history}/{job_id}").json()["status"] == "CANCELLED"
    assert all(api.app.state.external_validations.thread is None for api in public_replicas)
    with connect(postgres_credentials[0]) as db:
        db.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
        blocked = first.post(version_route + "/validate", json=request)
        assert blocked.status_code == 503, blocked.text
        assert db.execute("SELECT count(*) FROM sim_external_validations.jobs").fetchone()[0] == 1


def test_serial_model_options_on_an_empty_site_and_after_registration(public_replicas, postgres_credentials):
    from local_platform.persistence.postgres import connect
    from local_platform.robocasa_execution import model_registry as casa
    from local_platform.robotwin_execution import model_registry as twin

    first, second = public_replicas
    for index, (kind, family) in enumerate((("robotwin", twin), ("robocasa", casa)), 1):
        route = f"/api/{kind}-serial-executions/model-options"
        empty = first.get(route)
        assert empty.status_code == 200, empty.text
        before, = empty.json()["items"]
        assert before["id"] is None and before["execution_profile"] == family.PROFILE
        assert before["status"] == "NOT_INSTALLED" and "集群" in before["error"]
        record = dict(id=f"{index:016x}", algorithm=family.ALGORITHM, execution_profile=family.PROFILE,
                      name=kind, benchmark_id=kind, status="REJECTED", model_ready=False, error="test refusal")
        with connect(postgres_credentials[0]) as db:
            db.execute("INSERT INTO sim_models.models(id,payload) VALUES(%s,%s)", (record["id"], json.dumps(record)))
        shown = second.get(route)
        assert shown.status_code == 200, shown.text
        row, = shown.json()["items"]
        assert row["id"] == record["id"] and row["status"] == "REJECTED" and not row["model_ready"]


def test_native_comparison_lists_an_empty_postgres_workspace(public_replicas):
    first, second = public_replicas
    for api in (first, second):
        choices = api.get("/api/protocol-comparison-sources/native/libero_native")
        assert choices.status_code == 200, choices.text
        assert choices.json() == {"items": [], "total": 0, "offset": 0, "limit": 10}


@pytest.mark.parametrize("route", ["/api/runs", "/api/batches"])
def test_keyed_submissions_share_one_preflight_and_queue_row(public_replicas, postgres_credentials, monkeypatch, route):
    from local_platform.persistence.postgres import connect

    managers = [api.app.state.manager for api in public_replicas]
    started, release = Event(), Event()
    preparations = []

    def prepare(spec):
        preparations.append(spec.task_id)
        started.set()
        assert release.wait(10)
        return None

    catalog = [{"id": "libero", "backends": [{"id": "mujoco"}], "tasks": [{"id": "one"}]}]
    for manager in managers:
        monkeypatch.setattr(manager, "prepare", prepare)
        monkeypatch.setattr(manager, "inspect", lambda: (catalog, {}))
    body = {"benchmark_id": "libero"}
    if route == "/api/runs":
        body.update(task_id="one", backend_id="mujoco")
    headers = {"Idempotency-Key": "shared"}
    with connect(postgres_credentials[0]) as db, ThreadPoolExecutor(2) as pool:
        first = pool.submit(public_replicas[0].post, route, json=body, headers=headers)
        try:
            assert started.wait(8)
            second = pool.submit(public_replicas[1].post, route, json=body, headers=headers)
            deadline = time.monotonic() + 5
            while not db.execute("""SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory'
                    AND NOT granted AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))""").fetchone()[0]:
                assert time.monotonic() < deadline, "The second API did not wait for the keyed preflight"
                time.sleep(.01)
        finally:
            release.set()
        replies = [first.result(), second.result()]
        assert [r.status_code for r in replies] == [202, 202], [r.text for r in replies]
        assert replies[0].json()["id"] == replies[1].json()["id"]
        assert preparations == ["one"] and all(manager.queue.empty() for manager in managers)
        assert db.execute("SELECT count(*) FROM business_work WHERE lane='run'").fetchone()[0] == 1
        assert public_replicas[1].post(route, json={**body, "seed": 17}, headers=headers).status_code == 409


def test_resource_upload_readback_and_gc_follow_the_declared_version(public_replicas):
    from tests.resources import test_resource_files as resource

    a, b = public_replicas
    record = resource.create(a)
    route = resource.base(record)
    assert b.get(route).json()["complete"] is False
    assert resource.put(a, record, b"x" * len(resource.XML)).status_code == 422
    assert resource.put(a, record).status_code == 200
    assert resource.put(b, record).status_code == 200
    reply = b.get(route + "/content", params={"path": "scene.xml"})
    assert reply.status_code == 200 and reply.content == resource.XML
    assert reply.headers["etag"] == '"' + resource.declaration("scene.xml", resource.XML)["sha256"] + '"'
    assert b.post(route + "/checks").json()["status"] == "passed"
    assert b.get(route + "/content", params={"path": "absent.xml"}).status_code == 404
    plan = a.post("/api/resource-byte-gc/preview").json()
    assert plan["candidates"] == []
    execute = "/api/resource-byte-gc/" + plan["id"] + "/execute"
    assert b.post(execute, json={"sha256": "0" * 64}).status_code == 409
    result = b.post(execute, json={"sha256": plan["sha256"]}).json()
    assert result["status"] == "completed" and result["removed_bindings"] == 0
    assert a.post(execute, json={"sha256": plan["sha256"]}).json() == result
    assert a.get(route + "/content", params={"path": "scene.xml"}).content == resource.XML
    assert a.app.state.protocol.store.db.execute("SELECT count(*) FROM domain_artifact_paths").fetchone()[0] == 1


@contextmanager
def live_replica(directory, headers):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        command = [sys.executable, "-B", "-m", "uvicorn", "local_platform.app.split_api:create_api",
                   "--factory", "--fd", str(listener.fileno()), "--no-access-log", "--log-level", "warning"]
        proc = subprocess.Popen(command, env={**os.environ, "SIM_PLATFORM_DATA": str(directory)},
                                pass_fds=(listener.fileno(),), stdout=subprocess.DEVNULL)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=10, trust_env=False) as client:
            deadline = time.monotonic() + 30
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    if client.get("/readyz", timeout=.5).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.05)
            else:
                raise AssertionError("The disposable API did not reach readiness")
            yield client
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_report_download_after_publishing_api_process_exits(public_environment, postgres_credentials,
                                                           tmp_path, monkeypatch, request):
    with monkeypatch.context() as seed:
        seed.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(postgres_credentials[0]))
        ledger = request.getfixturevalue("historical_ledger")
        for name in ("left", "right"):
            record = ledger.create(name)
            ledger.attempt(record, 0)
            ledger.attempt(record, 1, success=False)
    with live_replica(tmp_path / "publisher", public_environment) as publisher:
        response = publisher.post("/api/protocol-comparisons", json={"execution_ids": ["left", "right"]})
        assert response.status_code == 200, response.text
        snapshot = response.json()
        export = publisher.get(snapshot["download_url"])
        assert export.status_code == 200
    with live_replica(tmp_path / "replacement", public_environment) as reader:
        detail = "/api/protocol-comparisons/" + snapshot["id"]
        assert reader.get(detail).json() == snapshot
        assert len(reader.get(detail + "/executions/left/cases").json()["items"]) == 2
        assert reader.get(snapshot["download_url"]).content == export.content


def test_public_process_restart_keeps_http_receipts_and_resource_bytes(public_environment, tmp_path):
    from tests.resources import test_resource_files as resource

    request = {"name": "进程切换", "selection": selection()}
    key = {"Idempotency-Key": "process-switch"}
    with live_replica(tmp_path / "process-b", public_environment) as b:
        with live_replica(tmp_path / "process-a", public_environment) as a:
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda c: c.post("/api/protocol-plans", json=request, headers=key), (a, b)))
            assert [r.status_code for r in replies] == [201, 201]
            frozen = replies[0].json()
            assert replies[1].json() == frozen
            asset = resource.create(a)
            assert resource.put(a, asset).status_code == 200
        with live_replica(tmp_path / "replacement-a", public_environment) as replacement:
            assert replacement.post("/api/protocol-plans", json=request, headers=key).json() == frozen
            assert replacement.post("/api/protocol-plans", json={**request,"name":"其他"}, headers=key).status_code == 409
            for replica in (b, replacement):
                downloaded = replica.get(resource.base(asset) + "/content", params={"path": "scene.xml"})
                assert downloaded.status_code == 200 and downloaded.content == resource.XML
                assert replica.get("/api/protocol-plans").json()["total"] == 1


def test_per_benchmark_probes_use_distinct_tasks_and_coalesce_across_replicas(public_environment, tmp_path, monkeypatch):
    from local_platform.cluster_execution.configuration import ClusterProfile, GPUClass
    from local_platform.execution_capacity.resources import Resources

    path = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    config = json.loads(path.read_bytes())
    for key, pin in (("maniskill", "a"), ("libero", "b")):
        gpu = GPUClass("test", "test", 8192, {"nvidia.com/gpu.product": "test",
                       "execution.sim-platform.io/gpu-sharing": "exclusive"})
        profile = ClusterProfile(key, f"test/{key}@sha256:" + pin * 64,
                                 ("runtime.probe", "service.evaluation_preflight", "service.evaluation"),
                                 Resources(2, 4096, 4096, 4096), gpu_class=gpu)
        config["profiles"].append(asdict(profile))
        config["routes"]["generic_run." + key] = key
    path.write_text(json.dumps(config))

    def replica(name):
        monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / name))
        return TestClient(create_api(), headers=public_environment)

    def statuses(api):
        response = api.get("/api/benchmarks")
        assert response.status_code == 200, response.text
        return {x["id"]: x["runtime_inspection"] for x in response.json()["items"]}

    with replica("first") as first, replica("second") as second:
        assert statuses(first)["maniskill"]["state"] == "unchecked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda api: api.get("/api/system?refresh=true"), (first, second)))
        assert [r.status_code for r in responses] == [202, 202], [r.text for r in responses]
        assert all(r.json()["runtime_inspection"]["refreshing"] for r in responses)
        queued = statuses(first)
        assert queued == statuses(second)
        assert queued["maniskill"]["task_id"] != queued["libero"]["task_id"]
        assert "未配置" in queued["robocasa"]["error"]
        assert all(queued[k]["phase"] == "QUEUED" for k in ("libero", "maniskill"))
        store = first.app.state.protocol.store
        with store.unit_of_work(read_only=True):
            assert store.db.execute("SELECT count(*) FROM tasks WHERE scope='runtime_inspection'").fetchone()[0] == 2

    with replica("restarted") as restarted:
        assert statuses(restarted) == queued
        task = queued["maniskill"]["task_id"]
        revision = restarted.get(f"/api/v2/tasks/{task}").json()["revision"]
        response = restarted.post(f"/api/v2/tasks/{task}/cancel", json={"expected_revision": revision},
                                  headers={"Idempotency-Key": "cancel-maniskill"})
        assert response.status_code == 202
        cancelled = statuses(restarted)
        assert cancelled["maniskill"]["phase"] == "CANCELLED" and cancelled["libero"] == queued["libero"]
        response = restarted.get("/api/benchmarks?refresh=true").json()
        assert response["runtime_inspection"]["refreshing"]
        assert statuses(restarted)["maniskill"]["task_id"] != task
        assert statuses(restarted)["libero"] == queued["libero"]
