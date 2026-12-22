"""Independent HTTP and orchestration entry points with PostgreSQL and a simulated Kubernetes API."""

from contextlib import closing, contextmanager
from dataclasses import asdict, replace
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from local_platform.cluster_execution import KubernetesClient
from local_platform.cluster_execution.kubernetes import KubernetesError
from local_platform.cluster_execution.models import AttemptFenced
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution.sealed_result import sealed_probe_result
from tests.cluster_execution.test_postgres_tasks import worker_finished

base_rig = cluster.rig


def split_config(base_rig, tmp_path):
    config = replace(
        base_rig.config,
        callback_url="https://sim-api.example/internal/v1",
        controller_input_root=str(tmp_path / "inputs"),
        controller_output_root=str(tmp_path / "outputs"),
    )
    path = tmp_path / "cluster.json"
    doc = asdict(config)
    doc.update(schema="sim-platform-cluster.v1", profiles=list(doc["profiles"].values()))
    path.write_text(json.dumps(doc))
    return config, path


@pytest.fixture
def api_db(postgres_credentials, tmp_path):
    with api_role(postgres_credentials[0], tmp_path / "api-db-credential") as binding:
        yield binding


@contextmanager
def api_role(credential, path):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from local_platform.persistence.access import grant_api_role

    role = "test_api_" + secrets.token_hex(12)
    dsn = credential.read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            grant_api_role(credential, role)
            with path.open("xb") as stream:
                path.chmod(0o600)
                stream.write(make_conninfo(dsn, options="-c role=" + role).encode())
            yield path, role
        finally:
            db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize('component', ['ledger', 'domain'])
def test_split_replica_recovers_broken_session_at_process_boundary(
    postgres_credentials, api_db, base_rig, monkeypatch, tmp_path, component
):
    import psycopg
    from local_platform.app.split_api import create_api
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    _, config_path = split_config(base_rig, tmp_path)
    monkeypatch.setenv('SIM_PLATFORM_CLUSTER_CONFIG', str(config_path))
    monkeypatch.setenv('SIM_PLATFORM_DATA', str(tmp_path / 'api'))
    monkeypatch.setenv('SIM_PLATFORM_DATABASE_CREDENTIAL_FILE', str(api_db[0]))
    monkeypatch.setenv('SIM_PLATFORM_AUTH_TOKEN', secrets.token_hex(32))
    app = create_api()
    with TestClient(app) as replica, connect(credential) as admin:
        assert replica.get('/livez').status_code == replica.get('/readyz').status_code == 200
        session = app.state.protocol.store.db if component == 'ledger' else app.state.runs.db.connection
        own_pid = session.execute('SELECT pg_backend_pid()').fetchone()[0]
        assert admin.execute('SELECT pg_terminate_backend(%s, 5000)', (own_pid,)).fetchone()[0]
        with pytest.raises(psycopg.OperationalError):
            session.execute('SELECT 1')
        assert replica.get('/readyz').status_code == 503
        assert replica.get('/livez').status_code == 503
    with TestClient(create_api()) as restarted:
        assert restarted.get('/livez').status_code == restarted.get('/readyz').status_code == 200


def test_api_and_orchestrator_have_separate_authority(postgres_credentials, api_db, base_rig, monkeypatch, tmp_path):
    from local_platform.app.split_api import create_api
    from local_platform.app.orchestrator import Orchestrator
    from local_platform.migration.importer import activate
    from psycopg.errors import InsufficientPrivilege

    credential, signing_key = postgres_credentials
    activate(credential, empty=True)
    platform_token = secrets.token_hex(32)
    config, config_path = split_config(base_rig, tmp_path)
    monkeypatch.setenv("SIM_PLATFORM_CLUSTER_CONFIG", str(config_path))
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "api"))
    monkeypatch.setenv("SIM_PLATFORM_AUTH_TOKEN", platform_token)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
    monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
    clients = []

    def kube_client(cfg):
        clients.append(cfg.namespace)
        return KubernetesClient(
            "https://kube.example", cfg.namespace, client=httpx.Client(transport=base_rig.kube.transport)
        )

    monkeypatch.setattr(KubernetesClient, "from_configuration", staticmethod(kube_client))
    hdr = {"Authorization": "Bearer " + platform_token}
    submission = {"scope": "test", "run_id": "separate", "handler": "cpu.probe", "payload": {}}
    app = create_api()
    with TestClient(app) as api:
        assert api.get("/readyz").status_code == 200
        assert api.get("/api/runs", headers=hdr).json()["items"] == []
        db = app.state.protocol.store.db
        assert db.execute("SELECT current_user").fetchone()[0] == api_db[1]
        for query in (
            "UPDATE observed_pods SET eligible=true",
            "DELETE FROM publications",
            "UPDATE tasks SET current_attempt_id=NULL",
        ):
            with pytest.raises(InsufficientPrivilege):
                db.execute(query)
        assert api.post("/api/v2/tasks", json=submission).status_code == 401
        headers = {**hdr, "Idempotency-Key": "separate"}
        created = api.post("/api/v2/tasks", headers=headers, json=submission)
        assert created.status_code == 202
        receipt = created.json()
        assert api.post("/api/v2/tasks", headers=headers, json=submission).json() == receipt
        assert api.get(receipt["status_url"], headers=hdr).json()["attempts"] == []
        assert clients == [] and not base_rig.kube.objects["jobs"]
        with pytest.raises(AttemptFenced, match="orchestrator"):
            app.state.protocol.store.database.issue_token("never-issued")
        monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing_key))
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
        with closing(Orchestrator.from_environment()) as controller:
            with closing(Orchestrator.from_environment()) as standby:
                assert controller.health()["role"] == "primary"
                assert standby.health()["role"] == "standby" and standby.health()["ready"]
                assert not standby.reconcile_once()
                assert api.get(receipt["status_url"], headers=hdr).json()["attempts"] == []
            controller.reconcile_once()
            attempts = api.get(receipt["status_url"], headers=hdr).json()["attempts"]
            assert len(attempts) == 1
            attempt_id = attempts[0]["attempt_id"]
            attempt = controller.executor.store.get(attempt_id)
            job = base_rig.kube.objects["jobs"][attempt["job_name"]]
            pod = base_rig.kube.pod(job)
            worker = {"Authorization": "Bearer " + controller.executor.store.worker_token(attempt_id)}
            identity = {"fencing_token": attempt["fencing_token"], "pod_uid": pod["metadata"]["uid"]}
            evidence = {
                "schema": "sim-platform-bootstrap.v1",
                "cpu_slots": 1,
                "cpu_quota_slots": 1,
                "memory_limit_mib": 512,
                "gpu_devices": [],
                "cuda_visible_uuids": [],
                "image_digest": base_rig.profile.image,
            }
            start = {**identity, "evidence": evidence}
            prefix = "/internal/v1/attempts/" + attempt_id
            assert api.post(prefix + "/grant", json=start).status_code == 401
            assert api.post(prefix + "/grant", headers=hdr, json=start).status_code == 403
            assert api.post(prefix + "/grant", headers=worker, json=start).status_code == 425
            # A lost placement observation must hold this bootstrap at 425, both
            # before its first observation and after a previously valid one.
            def placement_unavailable(profile, *, assigned_node, attempt_id):
                assert attempt_id == attempt["attempt_id"]
                assert assigned_node == pod["spec"]["nodeName"]
                raise KubernetesError("GET", "/apis/node.k8s.io/v1/runtimeclasses", 503)

            for previously_observed in (False, True):
                if previously_observed:
                    controller.executor.reconcile(attempt_id)
                with monkeypatch.context() as patch:
                    patch.setattr(controller.executor, "_validate_placement", placement_unavailable)
                    with pytest.raises(KubernetesError, match="503"):
                        controller.executor.reconcile(attempt_id)
                    pending = api.post(prefix + "/grant", headers=worker, json=start)
                    assert pending.status_code == 425 and pending.headers["Retry-After"] == "1"
            container = pod["spec"]["containers"][0]
            image = container["image"]
            container["image"] = "unverified/image:other"
            controller.reconcile_once()
            assert api.post(prefix + "/grant", headers=worker, json=start).status_code == 403
            container["image"] = image
            controller.reconcile_once()
            invalid = {**start, "evidence": {**evidence, "memory_limit_mib": 256}}
            assert api.post(prefix + "/grant", headers=worker, json=invalid).status_code == 403
            grant = api.post(prefix + "/grant", headers=worker, json=start)
            assert grant.status_code == 200
            assert 0 < grant.json()["worker_lease"]["remaining_seconds"] <= 60
            replay = api.post(prefix + "/grant", headers=worker, json=start).json()
            assert replay["worker_lease"]["expires_at"] == grant.json()["worker_lease"]["expires_at"]
        monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
        with TestClient(create_api()) as restarted:
            assert restarted.post(prefix + "/heartbeat", headers=worker, json=identity).status_code == 200
            monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
            with closing(Orchestrator.from_environment()) as controller:
                controller.reconcile_once()
                attempt = controller.executor.store.get(attempt_id)
                output = sealed_probe_result(config, attempt)
                finished = {**identity, "result": output}
                response = restarted.post(prefix + "/complete", headers=worker, json=finished)
                assert response.status_code == 200
                assert response.json()["candidate_receipt"]["attempt_id"] == attempt_id
                assert api.post(prefix + "/complete", headers=worker, json=finished).json() == response.json()
                changed = {**identity, "result": {**output, "status": "failed"}}
                conflict = api.post(prefix + "/complete", headers=worker, json=changed)
                assert conflict.status_code == 409 and conflict.json()["detail"] == "RESULT_CONFLICT"
                assert api.get(receipt["status_url"], headers=hdr).json()["status"] == "FINALIZING"
                worker_finished(SimpleNamespace(kube=base_rig.kube), attempt, pod)
                controller.reconcile_once()
                controller.reconcile_once()
                terminal = api.get(receipt["status_url"], headers=hdr).json()
                assert terminal["status"] == "SUCCEEDED" and terminal["attempts"][0]["attempt_id"] == attempt_id
                assert len(terminal["attempts"]) == 1
                assert controller.executor.store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
                follow = restarted.post(
                    "/api/v2/tasks",
                    headers={**hdr, "Idempotency-Key": "interrupt"},
                    json={**submission, "run_id": "interrupt"},
                ).json()
                controller.reconcile_once()
                item = restarted.get(follow["status_url"], headers=hdr).json()["attempts"][0]
                active = controller.executor.store.get(item["attempt_id"])
                second_job = base_rig.kube.objects["jobs"][active["job_name"]]
                second_pod = base_rig.kube.pod(second_job, name="worker-two")
                second_auth = {
                    "Authorization": "Bearer " + controller.executor.store.worker_token(active["attempt_id"])
                }
                second_id = {"fencing_token": active["fencing_token"], "pod_uid": second_pod["metadata"]["uid"]}
                path = "/internal/v1/attempts/" + active["attempt_id"]
                controller.reconcile_once()
                assert (
                    restarted.post(
                        path + "/grant", headers=second_auth, json={**second_id, "evidence": evidence}
                    ).status_code
                    == 200
                )
                duplicate = {**second_id, "pod_uid": "a-different-pod", "evidence": evidence}
                assert restarted.post(path + "/grant", headers=second_auth, json=duplicate).status_code == 409
            current = api.get(follow["status_url"], headers=hdr).json()
            stop = api.post(
                follow["status_url"] + "/cancel",
                headers={**hdr, "Idempotency-Key": "stop"},
                json={"expected_revision": current["revision"]},
            )
            assert stop.status_code == 202 and stop.json()["status"] == "CANCELLING"
            assert "deletionTimestamp" not in second_job["metadata"]
            assert restarted.post(path + "/heartbeat", headers=second_auth, json=second_id).json()["cancelled"]
            assert (
                restarted.post(
                    path + "/complete", headers=second_auth, json={**second_id, "result": output}
                ).status_code
                == 403
            )
            with closing(Orchestrator.from_environment()) as controller:
                controller.reconcile_once()
                assert second_job["metadata"]["deletionTimestamp"]
                assert not controller.executor.store.get(active["attempt_id"])["cleanup_complete"]
                worker_finished(SimpleNamespace(kube=base_rig.kube), active, second_pod)
                controller.reconcile_once()
            final = api.get(follow["status_url"], headers=hdr).json()
            assert final["status"] == "CANCELLED" and len(final["attempts"]) == 1
            retry_headers = {**hdr, "Idempotency-Key": "retry-cancelled-task"}
            retried = api.post(
                follow["status_url"] + "/retry", headers=retry_headers, json={"expected_revision": final["revision"]}
            )
            assert retried.status_code == 202 and retried.json()["status"] == "QUEUED"
            assert (
                restarted.post(
                    follow["status_url"] + "/retry",
                    headers=retry_headers,
                    json={"expected_revision": final["revision"]},
                ).json()
                == retried.json()
            )


def test_standalone_tls_process_serves_persisted_receipt(postgres_credentials, api_db, base_rig, tmp_path):
    from local_platform.migration.importer import activate

    activate(postgres_credentials[0], empty=True)
    _, config = split_config(base_rig, tmp_path)
    cert, key = tmp_path / "test.crt", tmp_path / "test.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-out",
            str(cert),
            "-keyout",
            str(key),
        ],
        check=True,
        capture_output=True,
    )
    token = secrets.token_hex(32)
    env = {k: os.environ[k] for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH") if k in os.environ}
    env.update(
        HOME=str(tmp_path),
        PYTHONDONTWRITEBYTECODE="1",
        SIM_PLATFORM_DATA=str(tmp_path / "api-files"),
        SIM_PLATFORM_RUNTIME_HOME=str(tmp_path / "runtime"),
        SIM_PLATFORM_DATABASE_CREDENTIAL_FILE=str(api_db[0]),
        SIM_PLATFORM_CLUSTER_CONFIG=str(config),
        SIM_PLATFORM_AUTH_TOKEN=token,
    )
    body = {"scope": "test", "run_id": "tls-process", "handler": "cpu.probe", "payload": {}}
    original = None
    for _ in range(2):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            url = "https://127.0.0.1:" + str(listener.getsockname()[1])
            command = [
                sys.executable,
                "-B",
                "-m",
                "uvicorn",
                "local_platform.app.split_api:create_api",
                "--factory",
                "--fd",
                str(listener.fileno()),
                "--ssl-keyfile",
                str(key),
                "--ssl-certfile",
                str(cert),
                "--no-access-log",
            ]
            with (tmp_path / "process.log").open("ab") as log:
                proc = subprocess.Popen(command, env=env, pass_fds=(listener.fileno(),), stdout=log, stderr=log)
                try:
                    with httpx.Client(
                        base_url=url, verify=ssl.create_default_context(cafile=str(cert)), trust_env=False, timeout=0.5
                    ) as api:
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline and proc.poll() is None:
                            try:
                                if api.get("/readyz").status_code == 200:
                                    break
                            except httpx.TransportError:
                                time.sleep(0.05)
                        else:
                            pytest.fail("Standalone TLS API did not become ready")
                        response = api.post(
                            "/api/v2/tasks",
                            json=body,
                            headers={"Authorization": "Bearer " + token, "Idempotency-Key": "same-key"},
                        )
                        assert response.status_code == 202
                        if original is None:
                            original = response.json()
                        assert response.json() == original
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
