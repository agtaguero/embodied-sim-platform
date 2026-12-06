"""Native workbench receipts with independent API replicas, real PG and versioned S3."""
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from local_platform.app.orchestrator import Orchestrator
from local_platform.app.split_api import create_api
from local_platform.cluster_execution import KubernetesClient
from local_platform.cluster_execution.artifact_store.worker_io import upload_outputs
from local_platform.cluster_execution.worker import _sealed_completion
from local_platform.persistence.postgres import connect
from tests.cluster_execution.test_postgres_tasks import worker_finished
from tests.cluster_execution.test_profile_v2 import cpu_profile
from tests.control_plane import test_postgres_public_domains as domains
from tests.evaluation.test_protocol_plans import create, selection

public_environment = domains.public_environment
objects = domains.objects
api_db = domains.api_db
base_rig = domains.base_rig
ROOT = "/api/robodojo-executions"


@pytest.fixture(params=["legacy", "v2"])
def native_apis(public_environment, base_rig, tmp_path, monkeypatch, request):
    path = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    config = json.loads(path.read_bytes())
    profile = config["profiles"][0]
    if request.param == "v2":
        profile = cpu_profile(base_rig.profile)
        profile["placement"] = {"priorityClassName": "sim-batch"}
        base_rig.kube.objects["priorityclasses"] = {
            "sim-batch": {"metadata": {"name": "sim-batch"}, "preemptionPolicy": "Never"}
        }
        profile["budgets"].update(queue_wait_seconds=180, startup_seconds=180, wall_seconds=1800)
        config["profiles"][0] = profile
    else:
        profile["wall_seconds"] = 1800
    profile["handlers"].extend(["service.native", "service.native_preflight"])
    config["routes"]["robodojo_native"] = profile["id"]
    path.write_text(json.dumps(config))
    with ExitStack() as stack:
        replicas = []
        for name in ("replica-a", "replica-b"):
            monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / name))
            replicas.append(stack.enter_context(TestClient(create_api(), headers=public_environment)))
        yield replicas


def finish_check(api, owner, kube, check_id, directory, *, model_id, reported_profile=None):
    """A synthetic Worker result. Callbacks, object publication and fencing run unchanged."""
    owner.reconcile_once()
    task = api.get("/api/v2/tasks/" + check_id).json()
    aid = task["current_attempt_id"]
    attempt = owner.executor.store.get(aid)
    envelope = attempt["envelope"]
    pod = kube.pod(kube.objects["jobs"][attempt["job_name"]], phase="Pending")
    owner.reconcile_once()
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": 1,
                "memory_limit_mib": 512, "gpu_devices": [], "cuda_visible_uuids": [],
                "image_digest": envelope["image_digest"]}
    pod_uid = pod["metadata"]["uid"]
    token = owner.executor.store.worker_token(aid)

    def call(operation, **fields):
        result = api.post(f"/internal/v1/attempts/{aid}/{operation}", headers={"Authorization": "Bearer " + token},
                          json={"pod_uid": pod_uid, "fencing_token": attempt["fencing_token"], **fields})
        assert result.status_code == 200, (operation, result.text)
        return result.json()

    pod["status"]["phase"] = "Running"
    call("grant", evidence=evidence)
    directory.mkdir()
    value = {"status": "succeeded", "cleanup_complete": True, "preflight": {"model_id": model_id},
             "cluster": {key: envelope[key] for key in ("image_digest", "profile_id", "profile_sha256")}}
    if reported_profile is not None:
        value["cluster"]["profile_id"] = reported_profile
    result = _sealed_completion(directory, value, envelope, pod_uid, evidence)
    manifest = json.loads((directory / "artifact-manifest.json").read_bytes())
    result.update(upload_outputs(SimpleNamespace(call=call), SimpleNamespace(check=lambda: call("heartbeat")),
                                 directory, manifest, result["artifacts"]))
    result["output_directory"] = str(Path(owner.executor.configuration.output_root) / attempt["scope"] /
                                     attempt["run_id"] / aid / pod_uid)
    call("complete", result=result)
    worker_finished(SimpleNamespace(kube=kube), attempt, pod)
    owner.reconcile_once()
    owner.reconcile_once()
    return aid


def test_refresh_freeze_and_cancel_use_one_check_per_immutable_input(native_apis, postgres_credentials,
                                                                     base_rig, tmp_path, monkeypatch):
    a, b = native_apis
    plan = create(a, selected=selection("robodojo-simulation42.v2", episodes=1))
    request = {"plan_id": plan["id"], "model_id": "robodojo-pi05-seed0", "name": "small plan"}
    headers = {"Prefer": "respond-async", "Idempotency-Key": "native-form"}

    def submit(api):
        reply = api.post(ROOT + "/preview", json=request, headers=headers)
        assert reply.status_code == 202, reply.text
        return reply.headers["Location"], reply.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        (location, first), (other_location, second) = list(pool.map(submit, (a, b)))
    assert location == other_location and first == second and first["status"] == "QUEUED"
    assert b.get(location).json() == first
    assert b.get(location.replace("robodojo", "libero")).status_code == 404
    assert b.post(ROOT, params={"check_id": first["id"]}, json=request).status_code == 409
    changed = dict(request, asset_component="assets-stack-bowls-seed0")
    conflict = b.post(ROOT + "/preview", headers=headers, json=changed)
    assert conflict.status_code == 409 and conflict.headers["Idempotency-Status"] == "terminal"
    assert b.post(ROOT, params={"check_id": first["id"]}, json=changed).status_code == 409

    credential, signing = postgres_credentials
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
    monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing))
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "controller"))
    monkeypatch.setattr(KubernetesClient, "from_configuration", staticmethod(lambda cfg:
        KubernetesClient("https://kube.example", cfg.namespace, client=httpx.Client(transport=base_rig.kube.transport))))
    with closing(Orchestrator.from_environment()) as owner:
        aid = finish_check(a, owner, base_rig.kube, first["id"], tmp_path / "output", model_id=request["model_id"])
    verified = b.get(location)
    assert verified.status_code == 200 and verified.json()["preview"]["ready"], verified.text
    assert verified.json()["attempt_id"] == aid
    warm = a.post(ROOT + "/preview", json=request, headers={**headers, "Idempotency-Key": "warm"})
    assert warm.json() == verified.json()
    assert b.post(ROOT + "/preview", json=request).json() == verified.json()["preview"]
    created = b.post(ROOT, params={"check_id": first["id"]}, json=request, headers={"Idempotency-Key": "freeze"})
    assert created.status_code == 201, created.text
    execution = created.json()
    assert execution["max_wall_seconds"] == 1800
    assert a.post(ROOT, json=request, headers={"Idempotency-Key": "freeze"}).json()["id"] == execution["id"]
    renamed = dict(request, name="independent second run")
    ready = a.post(ROOT + "/preview", json=renamed, headers={"Prefer": "respond-async"})
    assert ready.status_code == 200 and ready.headers["Location"] == location
    assert ready.json()["id"] == first["id"] and ready.json()["status"] == "SUCCEEDED"
    assert ready.json()["request"]["name"] == renamed["name"]
    assert ready.json()["preview"] == verified.json()["preview"]
    browser_headers = {"Prefer": "respond-async", "Idempotency-Key": "renamed-in-browser"}
    for client in (a, b):
        reply = client.post(ROOT + "/preview", json=renamed, headers=browser_headers)
        assert reply.status_code == 200 and reply.json() == ready.json()
    conflict = b.post(ROOT + "/preview", json=dict(renamed, name="different"), headers=browser_headers)
    assert conflict.status_code == 409 and conflict.headers["Idempotency-Status"] == "terminal"
    other = b.post(ROOT, json=renamed)
    assert other.status_code == 201 and other.json()["name"] == renamed["name"]
    assert other.json()["id"] != execution["id"]
    with connect(credential) as db:
        stored = db.execute("SELECT document FROM sim_runs.robodojo_executions WHERE id=%s", (other.json()["id"],)).fetchone()
        assert json.loads(stored[0])["cluster"]["preflight_attempt_id"] == aid
    stream = execution["streams"][0]["stream_id"]
    for action in ("execute-pending", "retry-failed", f"streams/{stream}/execute", f"streams/{stream}/resume"):
        rejected = a.post(f"{ROOT}/{execution['id']}/{action}", json={"wall_seconds": 86400})
        assert rejected.status_code == 422 and "1800" in rejected.text
    assert not any(row["run_id"] for row in a.get(ROOT + "/" + execution["id"]).json()["streams"])
    with connect(credential) as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE scope='native_preflight'").fetchone() == (1,)
    replacement = b.post(ROOT + "/preview", json=changed, headers={**headers, "Idempotency-Key": "changed"}).json()
    assert replacement["id"] != first["id"] and replacement["status"] == "QUEUED"
    cancel = b.post("/api/v2/tasks/" + replacement["id"] + "/cancel",
                    json={"expected_revision": replacement["revision"]}, headers={"Idempotency-Key": "cancel"})
    assert cancel.status_code == 202
    assert a.get(ROOT + "/checks/" + replacement["id"]).json()["status"] == "CANCELLED"
    assert a.get(location).json() == verified.json()
    # A replacement image has its own check even with identical form fields.
    path = Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    updated = json.loads(path.read_bytes())
    updated["profiles"][0]["image"] = "test/worker@sha256:" + "b" * 64
    path.write_text(json.dumps(updated))
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(native_apis[0].app.state.protocol.store.database.credential))
    monkeypatch.delenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
    monkeypatch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "new-image-api"))
    with TestClient(create_api(), headers=a.headers) as next_api:
        assert next_api.get(location).status_code == 409
        assert next_api.post(ROOT, params={"check_id": first["id"]}, json=request).status_code == 409
        next_check = next_api.post(ROOT + "/preview", headers={"Prefer": "respond-async"}, json=request)
        assert next_check.status_code == 202 and next_check.json()["id"] != first["id"]


@pytest.mark.parametrize("phase,desired", [("RECOVERY_REQUIRED", "RUN"), ("RUNNING", "CANCEL")])
def test_new_request_replaces_an_ineligible_check_and_replay_keeps_its_receipt(native_apis, postgres_credentials, phase, desired):
    a, b = native_apis
    plan = create(a, selected=selection("robodojo-simulation42.v2", episodes=1))
    body = {"plan_id": plan["id"], "model_id": "robodojo-pi05-seed0", "name": "check recovery"}
    headers = {"Prefer": "respond-async", "Idempotency-Key": "before-stop"}
    first = a.post(ROOT + "/preview", json=body, headers=headers)
    assert first.status_code == 202
    previous = first.json()["id"]
    # Arrange the two coordinator states without launching a Worker.
    with connect(postgres_credentials[0]) as db:
        db.execute("UPDATE tasks SET status=%s,desired_state=%s WHERE id=%s", (phase, desired, previous))
    prior = b.post(ROOT + "/preview", json=body, headers=headers)
    assert prior.json()["id"] == previous and prior.json()["status"] == phase
    assert a.post(ROOT, params={"check_id": previous}, json=body).status_code == 409
    next_check = b.post(ROOT + "/preview", json=body, headers={"Prefer": "respond-async"})
    assert next_check.status_code == 202 and next_check.json()["id"] != previous
    other = a.post(ROOT + "/preview", json=body, headers={**headers, "Idempotency-Key": "after-stop"})
    assert other.json()["id"] == next_check.json()["id"] and other.json()["status"] == "QUEUED"
    with connect(postgres_credentials[0]) as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE scope='native_preflight'").fetchone() == (2,)


@pytest.mark.parametrize("fault", [
    "missing-publication", "missing-result-ref", "wrong-result-profile", "temporary-outage", "publication-during-read",
])
def test_new_key_recovers_from_an_unusable_completed_check(native_apis, postgres_credentials, base_rig, tmp_path, monkeypatch, fault):
    a, b = native_apis
    plan = create(a, selected=selection("robodojo-simulation42.v2", episodes=1))
    body = {"plan_id": plan["id"], "model_id": "robodojo-pi05-seed0", "name": "recover completed check"}
    async_headers = {"Prefer": "respond-async"}
    original_key = {**async_headers, "Idempotency-Key": "original"}
    first = a.post(ROOT + "/preview", json=body, headers=original_key)
    assert first.status_code == 202
    old = first.json()["id"]
    credential, signing = postgres_credentials
    with monkeypatch.context() as patch:
        patch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
        patch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(signing))
        patch.setenv("SIM_PLATFORM_DATA", str(tmp_path / "controller"))
        patch.setattr(KubernetesClient, "from_configuration", staticmethod(lambda cfg:
            KubernetesClient("https://kube.example", cfg.namespace, client=httpx.Client(transport=base_rig.kube.transport))))
        with closing(Orchestrator.from_environment()) as owner:
            attempt_id = finish_check(a, owner, base_rig.kube, old, tmp_path / "completed", model_id=body["model_id"],
                                      reported_profile="other-profile" if fault == "wrong-result-profile" else None)
            completed_ref = owner.executor.store.get(attempt_id)["result"]["artifact_ref"]
    if fault == "missing-result-ref":
        from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
        resolve = ArtifactStore.resolve

        def resolve_available(store, project, ref, **options):
            if ref == completed_ref:
                raise KeyError("the prior registered output revision is missing")
            return resolve(store, project, ref, **options)

        monkeypatch.setattr(ArtifactStore, "resolve", resolve_available)
    if fault == "missing-publication":
        with connect(credential) as db:
            assert db.execute("DELETE FROM publications WHERE task_id=%s", (old,)).rowcount == 1
    if fault == "publication-during-read":
        from local_platform.cluster_execution.native_checks import NativeChecks
        verified = NativeChecks.verified
        entered, second, release = threading.Event(), threading.Event(), threading.Event()
        def slow(checks, *args):
            value = verified(checks, *args)
            if entered.is_set():
                second.set()
            entered.set()
            assert release.wait(10)
            return value
        monkeypatch.setattr(NativeChecks, "verified", slow)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fresh = pool.submit(a.post, ROOT + "/preview", json=body, headers={**async_headers, "Idempotency-Key": "new"})
            try:
                assert entered.wait(5)
                replay = pool.submit(b.post, ROOT + "/preview", json=body, headers=original_key)
                with connect(credential) as db:
                    source = db.execute("SELECT source_id FROM tasks WHERE id=%s", (old,)).fetchone()[0]
                    target = source.rsplit("-", 2)[-2]
                    assert len(target) == 64
                    assert db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,7342))", (target,)).fetchone()[0]
                assert second.wait(5)
                with connect(credential) as db:
                    assert db.execute("DELETE FROM publications WHERE task_id=%s", (old,)).rowcount == 1
            finally:
                release.set()
            next_check = fresh.result()
            assert next_check.status_code == 202 and next_check.json()["id"] != old
            assert replay.result().status_code == 409
        with connect(credential) as db:
            assert db.execute("SELECT count(*) FROM tasks WHERE scope='native_preflight'").fetchone() == (2,)
        return
    if fault == "temporary-outage":
        from local_platform.cluster_execution.runner import RemoteWorkerRunner
        from local_platform.execution_errors import VersionReadUnavailable

        def offline(*_args, **_kwargs):
            raise VersionReadUnavailable("synthetic temporary GET failure")

        with monkeypatch.context() as patch:
            patch.setattr(RemoteWorkerRunner, "verify", offline)
            assert b.get(first.headers["Location"]).status_code == 503
            assert a.post(ROOT + "/preview", headers=async_headers, json=body).status_code == 503
        recovered = b.post(ROOT + "/preview", headers=async_headers, json=body)
        assert recovered.status_code == 200 and recovered.json()["id"] == old
        with connect(credential) as db:
            assert db.execute("SELECT count(*) FROM tasks WHERE scope='native_preflight'").fetchone() == (1,)
        return
    assert b.get(first.headers["Location"]).status_code == 409
    assert a.post(ROOT, params={"check_id": old}, json=body).status_code == 409
    assert b.post(ROOT + "/preview", json=body, headers=original_key).status_code == 409
    # A fresh key and an unkeyed request on another API must elect only one replacement.
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda args: args[0].post(ROOT + "/preview", json=body, headers=args[1]),
                                [(a, {**async_headers, "Idempotency-Key": "replacement"}), (b, async_headers)]))
    assert [r.status_code for r in replies] == [202, 202]
    assert replies[0].json()["id"] == replies[1].json()["id"] != old
    with connect(credential) as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE scope='native_preflight'").fetchone() == (2,)


def test_sealed_form_read_errors_keep_the_same_number(native_apis, monkeypatch):
    from local_platform.cluster_execution.native_checks import NativeChecks

    a, b = native_apis
    plan = create(a, selected=selection("robodojo-simulation42.v2", episodes=1))
    body = {"plan_id": plan["id"], "model_id": "robodojo-pi05-seed0", "name": "receipt"}
    first = a.post(ROOT + "/preview", json=body, headers={"Prefer": "respond-async"})
    assert first.status_code == 202
    path = first.headers["Location"]
    for failure, code in [(KeyError("artifact_ref"), 409), (OSError("test storage offline"), 503)]:
        with monkeypatch.context() as patch:
            def unavailable(self, task, service):
                assert task["id"] == first.json()["id"]
                raise failure
            patch.setattr(NativeChecks, "request", unavailable)
            answer = b.get(path)
            assert answer.status_code == code
            if code == 503:
                assert answer.headers["Retry-After"] == "2"
    assert b.get(path).json() == first.json()


def test_last_browser_can_release_shared_preflight_across_replicas(native_apis):
    first, other = native_apis
    plan = create(first, selected=selection("robodojo-simulation42.v2", episodes=1))
    request = {"plan_id": plan["id"], "model_id": "robodojo-pi05-seed0", "name": "shared selection"}
    def select(api, key):
        response = api.post(ROOT + "/preview", json=request,
                            headers={"Prefer": "respond-async", "Idempotency-Key": key})
        assert response.status_code == 202, response.text
        return response.json()["id"]

    check = select(first, "selection-one")
    assert select(other, "selection-two") == check
    def withdraw(api, key):
        return api.post(ROOT + "/preview", params={"release_check": check}, json=request,
                        headers={"Idempotency-Key": key})

    assert withdraw(other, "unrelated").status_code == 409
    assert withdraw(other, "selection-one").status_code == 200
    assert withdraw(first, "selection-one").status_code == 200
    path = ROOT + "/checks/" + check
    assert other.get(path).json()["status"] == "QUEUED"
    assert withdraw(first, "selection-two").status_code == 200
    assert first.get(path).json()["status"] == "CANCELLED"
    assert select(other, "selection-three") != check
