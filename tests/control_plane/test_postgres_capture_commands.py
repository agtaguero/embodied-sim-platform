"""Two real API databases sessions, a simulated Pod observation and a live subprocess command port."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
import os
import sys
import threading
import time
from uuid import uuid4

import httpx
import pytest

from local_platform.app.factory import _compose
from local_platform.cluster_execution.artifact_store.bundles import freeze_inputs
from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.kubernetes import KubernetesClient
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.cluster_execution.service import ClusterService
from local_platform.cluster_execution.session import COMMAND_PROTOCOL, CaptureHTTPServer, CaptureSession
from local_platform.generation.cluster_capture import CaptureTransport
from local_platform.generation_control.capture_controller import CaptureController
from local_platform.persistence.business_queue import executing
from local_platform.persistence.postgres import application_connections
from tests.cluster_execution.test_capture_bridge import SCRIPT
from tests.cluster_execution.test_postgres_tasks import worker_finished
from tests.control_plane import test_postgres_public_domains as public

public_environment = public.public_environment
public_replicas = public.public_replicas
objects = public.objects
api_db = public.api_db
base_rig = public.base_rig


def until(load):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        item = load()
        if item:
            return item
        time.sleep(.01)
    pytest.fail("Expected a durable capture request or command")


def open_controller(stack, directory, config):
    directory.mkdir(mode=0o700)
    executor = stack.enter_context(closing(ClusterExecutor.from_configuration(directory, config)))
    cluster_service = ClusterService(executor)
    with application_connections(stack):
        services = _compose(directory, external_controller=cluster_service)
    broker = next(service for service in services[-1] if isinstance(service, CaptureController))
    broker.service.manager.compute_lock.start()
    stack.callback(broker.service.manager.compute_lock.close)
    return broker, executor, cluster_service


def test_async_capture_can_reload_and_cancel_before_a_worker_is_assigned(
    public_replicas, postgres_credentials, base_rig, tmp_path, monkeypatch
):
    from local_platform.persistence.postgres import connect

    a, b = public_replicas
    route = "/api/capture-requests"
    request = {"recipe_id": "test.portable", "max_wall_seconds": 60}
    key = str(uuid4())
    headers = {"Idempotency-Key": key}
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(postgres_credentials[0]))
    monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(postgres_credentials[1]))
    config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    monkeypatch.setattr(KubernetesClient, "from_configuration", staticmethod(lambda cfg: KubernetesClient(
        "https://kube.example", cfg.namespace, client=httpx.Client(transport=base_rig.kube.transport))))
    with connect(postgres_credentials[0]) as observer, ThreadPoolExecutor(2) as clients, ExitStack() as stack:
        first = clients.submit(a.post, route, json=request, headers=headers)
        session = until(lambda: observer.execute(
            "SELECT id FROM capture_requests WHERE request_key=%s", (key,)).fetchone())[0]
        try:
            reply = first.result(timeout=2)
            assert reply.status_code == 202
            assert reply.headers["Location"] == f"/api/capture-sessions/{session}"
            value = reply.json()
            assert value["id"] == session and value["status"] == "queued"
            assert value["request_key"] == key
            auth = {"X-Capture-Token": value["token"]}
            assert b.get(reply.headers["Location"]).status_code == 403
            assert b.get(reply.headers["Location"], headers=auth).json()["status"] == "queued"
            resume = f"{route}?resume_id={session}"
            assert b.post(resume, json=request, headers=headers).json() == value
            assert b.post(resume, json=request, headers={**headers, "Idempotency-Key": str(uuid4())}).status_code == 409
            assert b.post(resume, json={**request, "seed": 0}, headers=headers).status_code == 409
            assert observer.execute("SELECT count(*) FROM capture_requests").fetchone() == (1,)
            assert observer.execute("SELECT count(*) FROM task_attempts").fetchone() == (0,)
            stop = clients.submit(b.post, reply.headers["Location"] + "/cancel", headers={
                **auth, "X-Capture-Revision": str(value["revision"]), "Idempotency-Key": str(uuid4())})
            until(lambda: observer.execute("SELECT cancel_requested FROM capture_requests WHERE id=%s", (session,)).fetchone()[0])
            controller, _, _ = open_controller(stack, tmp_path / "queue-controller", config)
            controller.owner = controller.queue.own_lane("capture")
            try:
                work = controller.db.execute("SELECT * FROM business_work WHERE source_id=%s", (session,)).fetchone()
                controller._advance(work)
            finally:
                controller.queue.release_lane("capture")
            assert stop.result(timeout=3).json()["status"] == "cancelled"
            assert a.get(reply.headers["Location"], headers=auth).json()["status"] == "cancelled"
        finally:
            # Also release a legacy long-poll when running this regression against the baseline.
            observer.execute("UPDATE capture_requests SET phase='EXPIRED',error_status=409,error_detail='QUEUE_DEADLINE' "
                             "WHERE id=%s AND phase='QUEUED'", (session,))


def test_waiting_capture_http_calls_release_admission_locks(public_replicas, postgres_credentials):
    from psycopg.types.json import Jsonb
    from local_platform.persistence.postgres import connect

    a, b = public_replicas
    request = {"recipe_id": "test.portable", "max_wall_seconds": 60}
    with connect(postgres_credentials[0]) as observer, ThreadPoolExecutor(2) as clients:
        create_key = str(uuid4())
        create = clients.submit(a.post, "/api/capture-sessions", json=request, headers={"Idempotency-Key": create_key})
        session = until(lambda: observer.execute(
            "SELECT id FROM capture_requests WHERE request_key=%s", (create_key,)).fetchone())[0]
        def legacy_lock_is_free(key):
            return observer.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,6152))", (key,)).fetchone()[0]

        creation_unlocked = legacy_lock_is_free(create_key)
        observer.execute("UPDATE capture_requests SET phase='ACTIVE',initial_response=%s WHERE id=%s",
                         (Jsonb({"id": session, "revision": 0}), session))
        accepted = create.result(timeout=5)
        assert accepted.status_code == 201
        unlocked = []
        for revision, operation in enumerate(("heartbeat", "input")):
            key = str(uuid4())
            headers = {"X-Capture-Token": accepted.json()["token"], "X-Capture-Revision": str(revision), "Idempotency-Key": key}
            body = {"sequence": 1, "deadman": True, "velocity_m_s": [.01, 0, 0]} if operation == "input" else None
            route = f"/api/capture-sessions/{session}/{operation}"
            pending = clients.submit(b.post, route, json=body, headers=headers)
            until(lambda: observer.execute("SELECT 1 FROM capture_commands WHERE session_id=%s AND command_id=%s",
                                           (session, key)).fetchone())
            unlocked.append(legacy_lock_is_free(key))
            reply = {"id": session, "revision": revision + 1}
            observer.execute("UPDATE capture_commands SET state='DONE',response=%s WHERE session_id=%s AND command_id=%s",
                             (Jsonb(reply), session, key))
            assert pending.result(timeout=5).json() == reply
            assert a.post(route, json=body, headers=headers).json() == reply
        assert creation_unlocked and all(unlocked)


def test_expired_capture_creation_has_a_definitive_receipt(public_replicas, postgres_credentials):
    from local_platform.persistence.postgres import connect

    a, b = public_replicas
    headers = {"Idempotency-Key": str(uuid4())}
    body = {"recipe_id": "test.portable", "max_wall_seconds": 60}
    with connect(postgres_credentials[0]) as observer, ThreadPoolExecutor(1) as clients:
        pending = clients.submit(a.post, "/api/capture-sessions", json=body, headers=headers)
        identifier = until(lambda: observer.execute("SELECT id FROM capture_requests WHERE request_key=%s",
                                                     (headers["Idempotency-Key"],)).fetchone())[0]
        observer.execute("UPDATE capture_requests SET phase='EXPIRED',error_status=409,error_detail='QUEUE_DEADLINE' WHERE id=%s",
                         (identifier,))
        for reply in (pending.result(timeout=5), b.post("/api/capture-sessions", json=body, headers=headers)):
            assert reply.status_code == 409 and reply.json()["detail"] == "QUEUE_DEADLINE"
            assert reply.headers.get("Idempotency-Status") == "terminal"
        conflict = b.post("/api/capture-sessions", json={**body, "seed": 101}, headers=headers)
        assert conflict.status_code == 409 and conflict.json()["detail"] == "IDEMPOTENCY_CONFLICT"
        assert "Idempotency-Status" not in conflict.headers


def test_api_command_survives_controller_replacement_and_replays_once(
    public_replicas, postgres_credentials, base_rig, tmp_path, monkeypatch
):
    from psycopg.errors import InsufficientPrivilege

    a, b = public_replicas
    credential, signing = postgres_credentials
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
    monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing))
    config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    profile = replace(base_rig.profile, handlers=("capture","cpu.probe"))
    config = replace(config,profiles={profile.id:profile})
    monkeypatch.setattr(KubernetesClient,"from_configuration",staticmethod(lambda cfg: KubernetesClient(
        "https://kube.example",cfg.namespace,client=httpx.Client(transport=base_rig.kube.transport))))
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=3) as clients:
        first, executor, service = open_controller(stack, tmp_path / "first", config)
        request = {"recipe_id":"test.portable","max_wall_seconds":60}
        create_key = {"Idempotency-Key":str(uuid4())}
        create = clients.submit(a.post,"/api/capture-sessions",json=request,headers=create_key)
        first.owner = first.queue.own_lane("capture")
        try:
            work = until(lambda: first.queue.claim("capture",first.owner))
            identifier = work["source_id"]
            token = first.token(identifier)
            row = first._load(identifier)
            # Stand in for the target renderer's first frame. Admission, input reservation,
            # task/attempt allocation, Pod spec checks, worker authentication and grant all run.
            with executing(work["id"],first.owner), first.queue.reserve("task:capture",identifier):
                payload = freeze_inputs(executor.artifacts,{"probe.json":b"{}"}, {"probe":{"$input":"probe.json"}}, storage_mib=1024)
                attempt = executor.submit("capture",identifier,handler="capture",payload=payload,profile_id=profile.id)
            job = base_rig.kube.objects["jobs"][attempt["job_name"]]
            pod = base_rig.kube.pod(job)
            pod["status"]["podIP"] = "127.0.0.1"
            grant = {"schema":"sim-platform-bootstrap.v1","cpu_slots":1,"cpu_quota_slots":1,
                     "memory_limit_mib":512,"ephemeral_storage_free_mib":1000,"gpu_devices":[],
                     "cuda_visible_uuids":[],"image_digest":profile.image}
            callback_token = executor.store.worker_token(attempt["attempt_id"])
            executor.start_worker(attempt["attempt_id"],fencing_token=attempt["fencing_token"],
                                  pod_uid=pod["metadata"]["uid"], token=callback_token,evidence=grant)
            native = CaptureSession([sys.executable,"-u","-c",SCRIPT],cwd=tmp_path,environment=os.environ.copy(),
                session_id=attempt["attempt_id"],token=callback_token,timeout=5,command_receipts=True)
            stack.callback(native.close)
            server = CaptureHTTPServer(("127.0.0.1",0),native)
            listener = threading.Thread(target=server.serve_forever,daemon=True)
            listener.start()
            stack.callback(server.server_close)
            stack.callback(listener.join,5)
            stack.callback(server.shutdown)
            bridge = CaptureTransport(RemoteHandle(RemoteWorkerRunner(service), attempt))
            bridge.session = {"protocol":COMMAND_PROTOCOL,"port":server.server_port,"initial":native.initial}
            record = {"summary":{"id":identifier,"token_sha256":sha256(token.encode()).hexdigest(),
                                 "request":row["request"],"status":"running","steps":0,"execution_capacity":{"mode":"cpu"}},
                      "view":{"steps":0}, "spec":{"id":identifier}, "remote_capture":bridge,
                      "started":time.monotonic(), "owned":True}
            first.service.sessions[identifier] = record
            first._save(work,"ACTIVE",first.service._public(record),first._snapshot(record))
            created = create.result(timeout=5)
            assert created.status_code == 201 and created.json()["id"] == identifier
        finally:
            first.queue.release_lane("capture")

        replacement, _, _ = open_controller(stack, tmp_path / "replacement", config)
        replacement.start()
        stack.callback(replacement.close)
        route = "/api/capture-sessions/" + identifier
        auth = {"X-Capture-Token":token}
        assert b.get(route,headers=auth).json()["revision"] == 0
        assert b.get(route,headers={"X-Capture-Token":"wrong"}).status_code == 403
        assert b.post("/api/capture-sessions",json={**request,"seed":0},headers=create_key).status_code == 409
        packet = {"sequence":1,"deadman":True,"velocity_m_s":[.01,0,0]}
        command = {**auth,"Idempotency-Key":str(uuid4()),"X-Capture-Revision":"0"}
        reply = a.post(route+"/input",json=packet,headers=command)
        assert reply.status_code == 200, reply.text
        assert reply.json()["steps"] == 1 and reply.json()["revision"] == 1
        assert b.post(route+"/input",json=packet,headers=command).json() == reply.json()
        assert native.sequence == 1
        assert b.post(route+"/input",json={**packet,"deadman":False},headers=command).status_code == 409
        assert b.post(route+"/heartbeat",headers={**command,"Idempotency-Key":str(uuid4())}).status_code == 409
        assert b.post("/api/capture-sessions",json=request,headers=create_key).json() == created.json()
        with pytest.raises(InsufficientPrivilege):
            b.app.state.capture.db.execute("UPDATE capture_commands SET state='DONE'")

        cancelled = clients.submit(b.post,route+"/cancel",headers={**auth,"Idempotency-Key":str(uuid4()),
                                                                    "X-Capture-Revision":"1"})
        until(lambda: executor.store.get(attempt["attempt_id"])["cancelled_at"])
        native.close()
        worker_finished(base_rig,attempt,pod)
        result = cancelled.result(timeout=10)
        assert result.status_code == 200 and result.json()["status"] == "cancelled"
        assert a.get(route,headers=auth).json()["status"] == "cancelled"
        assert first.ledger.db.execute("SELECT count(*) FROM task_attempts").fetchone()[0] == 1
        assert first.ledger.db.execute("SELECT state FROM business_work WHERE id=%s",(work["id"],)).fetchone()[0] == "CANCELLED"
        bad = a.post("/api/capture-sessions",json={"recipe_id":"absent"},headers={"Idempotency-Key":"absent"})
        assert bad.status_code == 422
        assert b.post("/api/capture-sessions",json={"recipe_id":"absent"},headers={"Idempotency-Key":"absent"}).status_code == 422
