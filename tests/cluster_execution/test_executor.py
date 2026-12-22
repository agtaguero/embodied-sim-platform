"""HTTP-level Kubernetes contracts; these tests do not grant native qualification."""
from copy import deepcopy
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import json
import multiprocessing
import os
from types import SimpleNamespace

import httpx
import pytest

from local_platform.cluster_execution import (AttemptStore, ClusterConfiguration, ClusterExecutor,
                                              ClusterProfile, GPUClass, KubernetesClient, Volume)
from local_platform.cluster_execution.kubernetes import KubernetesError, KubernetesTransportUnavailable
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced, ClusterUnavailable, POD_FINALIZER
from local_platform.execution_capacity.resources import Resources


class FakeKubernetes:
    def __init__(self):
        self.objects = {kind: {} for kind in ("jobs", "pods", "secrets", "configmaps", "nodes",
                                                            "storageclasses", "persistentvolumeclaims", "persistentvolumes")}
        self.calls = []
        self.counter = 0
        self.transport = httpx.MockTransport(self.handle)

    def save(self, kind, value):
        self.counter += 1
        value = deepcopy(value)
        metadata = value.setdefault("metadata", {})
        metadata.setdefault("namespace", "tests")
        metadata.setdefault("uid", "uid-" + str(self.counter))
        metadata["resourceVersion"] = str(self.counter)
        self.objects[kind][metadata["name"]] = value
        return value

    def handle(self, request):
        self.calls.append(request)
        parts = request.url.path.split("/")
        if parts[-1] == "nodes":
            kind, name = "nodes", None
        elif parts[-2] in self.objects:
            kind, name = parts[-2:]
        else:
            kind, name = parts[-1], None
        items = self.objects[kind]
        if request.method == "GET":
            if name:
                return httpx.Response(200, json=items[name]) if name in items else httpx.Response(404)
            values = list(items.values())
            selectors = request.url.params.get("labelSelector", "")
            for selector in selectors.split(",") if selectors else []:
                key, separator, value = selector.partition("=")
                values = [item for item in values if key in item["metadata"].get("labels", {})
                          and (not separator or item["metadata"]["labels"][key] == value)]
            version = str(self.counter)
            if request.url.params.get("watch") == "true":
                return httpx.Response(200, content=json.dumps({"type":"BOOKMARK","object":{"metadata":{"resourceVersion":version}}}))
            return httpx.Response(200, json={"items": values, "metadata": {"resourceVersion":version}})
        body = json.loads(request.content)
        if request.method == "POST":
            if body["metadata"]["name"] in items:
                return httpx.Response(409)
            return httpx.Response(201, json=self.save(kind, body))
        if name not in items:
            return httpx.Response(404)
        if request.method == "DELETE":
            if body["preconditions"]["uid"] != items[name]["metadata"]["uid"]:
                return httpx.Response(409)
            items[name]["metadata"]["deletionTimestamp"] = "2026-11-16T00:00:00Z"
            if kind == "jobs":
                finalizers = items[name]["metadata"].setdefault("finalizers", [])
                if "foregroundDeletion" not in finalizers:
                    finalizers.append("foregroundDeletion")
            return httpx.Response(200, json=deepcopy(items[name]))
        if request.method == "PATCH":
            if (body["metadata"]["uid"] != items[name]["metadata"]["uid"]
                    or body["metadata"]["resourceVersion"] != items[name]["metadata"]["resourceVersion"]):
                return httpx.Response(409)
            items[name]["metadata"].update(body["metadata"])
            return httpx.Response(200, json=self.save(kind, items[name]))
        raise AssertionError(request.method)

    def pod(self, job, name="worker-one", phase="Running"):
        template = deepcopy(job["spec"]["template"])
        template["metadata"].update(name=name, namespace="tests", ownerReferences=[{
            "kind": "Job", "name": job["metadata"]["name"], "uid": job["metadata"]["uid"], "controller": True}])
        template["status"] = {"phase": phase, "containerStatuses": [{"name": "worker", "state": {"running": {}}}]}
        template["spec"]["nodeName"] = "worker-node"
        return self.save("pods", template)


@pytest.fixture
def rig(tmp_path):
    kube = FakeKubernetes()
    profile = ClusterProfile("cpu-test", "test/worker@sha256:" + "a" * 64, ("cpu.probe",), Resources(1, 512, 0, 1024))
    config = ClusterConfiguration("tests", "https://controller.example", {profile.id: profile},
        (Volume("inputs", "input-pvc", "/inputs"), Volume("outputs", "output-pvc", "/outputs", False)),
        token_path=None, ca_path=None)
    store = AttemptStore(tmp_path)
    client = KubernetesClient("https://kube.example", "tests", client=httpx.Client(transport=kube.transport))
    executor = ClusterExecutor(store, client, config)
    yield SimpleNamespace(kube=kube, profile=profile, config=config, store=store, executor=executor, client=client)
    store.close()
    client.client.close()


def submit(rig, **changes):
    args = {"handler": "cpu.probe", "payload": {}, "profile_id": "cpu-test", **changes}
    return rig.executor.submit("tests", "run-1", **args)


def start(rig, attempt, pod=None, evidence=None):
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    pod = pod or rig.kube.pod(job)
    evidence = evidence or {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": 1,
        "memory_limit_mib": 512, "ephemeral_storage_free_mib": 1000, "gpu_devices": [],
        "cuda_visible_uuids": [], "image_digest": rig.profile.image}
    auth = {"fencing_token": attempt["fencing_token"], "pod_uid": pod["metadata"]["uid"],
            "token": rig.store.worker_token(attempt["attempt_id"])}
    value = rig.executor.start_worker(attempt["attempt_id"], evidence=evidence, **auth)
    return value, auth, pod


def test_real_api_submission_idempotency_private_pvc_and_complete_resources(rig):
    attempt = submit(rig, payload={"input_subdirectory": "bundles/frozen"})
    duplicate = submit(rig, payload={"input_subdirectory": "bundles/frozen"})
    assert duplicate["attempt_id"] == attempt["attempt_id"]
    assert len(rig.kube.objects["jobs"]) == 1
    assert len(rig.kube.objects["secrets"]) == 1
    assert "worker_token" not in json.dumps(attempt)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    spec = job["spec"]["template"]["spec"]
    resources = spec["containers"][0]["resources"]
    assert resources["requests"] == resources["limits"] == {"cpu": "1", "memory": "512Mi", "ephemeral-storage": "1024Mi"}
    assert spec["automountServiceAccountToken"] is False
    mounts = {value["name"]: value for value in spec["containers"][0]["volumeMounts"]}
    assert mounts["outputs"]["subPath"] == "attempts/" + attempt["attempt_id"]
    assert mounts["inputs"]["subPath"] == "bundles/frozen"
    assert mounts["inputs"]["mountPath"] == "/inputs/bundles/frozen"
    assert spec["initContainers"][0]["resources"] == resources
    assert POD_FINALIZER in job["spec"]["template"]["metadata"]["finalizers"]
    assert any(call.method == "POST" and call.url.path.endswith("/jobs") for call in rig.kube.calls)


def test_nested_pvc_data_roots_keep_controller_and_worker_paths_aligned(rig):
    from dataclasses import replace
    rig.executor.configuration = replace(rig.config, input_root="/input-volume/data", output_root="/output-volume/data",
        volumes=(Volume("inputs", "input-pvc", "/input-volume", sub_path="tenant"),
                 Volume("outputs", "output-pvc", "/output-volume", False, sub_path="tenant")))
    attempt = submit(rig, payload={"input_subdirectory": "bundles/frozen"})
    spec = rig.kube.objects["jobs"][attempt["job_name"]]["spec"]["template"]["spec"]
    mounts = {value["name"]: value for value in spec["containers"][0]["volumeMounts"]}
    assert mounts["outputs"]["mountPath"] == "/output-volume/data"
    assert mounts["outputs"]["subPath"] == "tenant/data/attempts/" + attempt["attempt_id"]
    assert mounts["inputs"]["mountPath"] == "/input-volume/data/bundles/frozen"
    assert mounts["inputs"]["subPath"] == "tenant/data/bundles/frozen"
    assert repr(mounts["outputs"]["subPath"]) in spec["initContainers"][0]["command"][-1]


def test_bundle_index_and_active_runs_survive_reopen_and_rollback(rig):
    attempt = submit(rig, payload={"input_subdirectory": "bundles/frozen"})
    store = rig.store
    store.db.execute("DROP INDEX remote_attempt_by_input")
    store.close()
    store = AttemptStore(store.directory)
    try:
        for unreclaimed in (False, True):
            statements = []
            store.db.set_trace_callback(statements.append)
            assert store.references_input_bundle("bundles/frozen", unreclaimed_only=unreclaimed)
            store.db.set_trace_callback(None)
            assert "USING INDEX remote_attempt_by_input" in store.db.execute(
                "EXPLAIN QUERY PLAN " + statements[0]).fetchone()[-1]
        queries = []
        store.db.set_trace_callback(queries.append)
        for _ in range(3):
            assert store.unreclaimed_run_ids("tests") == {"run-1"}
        assert len(queries) == 1
        with pytest.raises(ValueError):
            with store.transaction():
                store.db.execute("UPDATE remote_attempts SET cleanup_complete=1 WHERE attempt_id=?", (attempt["attempt_id"],))
                assert not store.unreclaimed_run_ids("tests")
                raise ValueError("rollback")
        assert store.unreclaimed_run_ids("tests") == {"run-1"}
        store.db.execute("UPDATE remote_attempts SET cleanup_complete=1 WHERE attempt_id=?", (attempt["attempt_id"],))
        assert not store.unreclaimed_run_ids("tests")
        assert store.references_input_bundle("bundles/frozen")
        assert not store.references_input_bundle("bundles/frozen", unreclaimed_only=True)
    finally:
        store.close()


def test_failed_external_revalidation_revokes_worker_admission_but_keeps_history(rig):
    from dataclasses import replace
    rig.config.profiles[rig.profile.id] = replace(rig.profile,
        handlers=("cpu.probe", "service.external_validation"), external_host={"config_path": "config/model.json"})
    source = submit(rig, handler="service.external_validation", payload={"invocation": {}})
    _, auth, pod = start(rig, source)
    rig.executor.publish(source["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth)
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [{"state": {"terminated": {"exitCode": 0}}}]}
    rig.kube.objects["jobs"][source["job_name"]]["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
    rig.executor.reconcile(source["attempt_id"])
    rig.store.record_external_validation(source["attempt_id"], "model", "deployment", "c" * 64)
    target = rig.executor.submit("tests", "run-2", handler="cpu.probe", payload={}, profile_id=rig.profile.id)
    target_pod = rig.kube.pod(rig.kube.objects["jobs"][target["job_name"]], "target-worker")
    _, auth, _ = start(rig, target, target_pod)
    evidence = {"external_validation": {"model_id": "model", "deployment_id": "deployment", "proof_sha256": "c" * 64}}
    assert rig.executor.heartbeat(target["attempt_id"], evidence=evidence, **auth)["accepted"]
    rig.store.revoke_external_validation("model", "deployment")
    with pytest.raises(AttemptFenced, match="no registered"):
        rig.executor.heartbeat(target["attempt_id"], evidence=evidence, **auth)
    assert rig.store.get(source["attempt_id"])["state"] == "succeeded"


def test_duplicate_pod_never_starts_and_cancel_fences_late_result(rig):
    attempt = submit(rig)
    running, auth, pod = start(rig, attempt)
    assert running["state"] == "running"
    second = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]], "replacement")
    with pytest.raises(AttemptFenced, match="Another Pod"):
        start(rig, attempt, second)
    rig.executor.cancel(attempt["attempt_id"])
    assert rig.executor.heartbeat(attempt["attempt_id"], **auth)["cancelled"]
    with pytest.raises(AttemptFenced, match="Cancelled"):
        rig.executor.publish(attempt["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth)
    assert not rig.store.get(attempt["attempt_id"])["cleanup_complete"]


@pytest.mark.parametrize("previously_cancelling", [False, True])
def test_cancel_before_submission_finishes_without_remote_cleanup(rig, previously_cancelling):
    gpu = GPUClass("a100", "NVIDIA-A100", 40960, {"nvidia.com/gpu.product": "NVIDIA-A100",
        "execution.sim-platform.io/gpu-sharing": "exclusive"})
    profile = ClusterProfile("gpu-test", rig.profile.image, ("cpu.probe",), Resources(1, 512, 32768, 1024), gpu_class=gpu)
    rig.config.profiles[profile.id] = profile
    with pytest.raises(ClusterUnavailable, match="No nodes"):
        submit(rig, profile_id=profile.id)
    attempt = rig.store.list()[0]
    assert attempt["state"] == "prepared" and attempt["submitted_at"] is None
    assert not any(rig.kube.objects[kind] for kind in ("jobs", "pods", "secrets", "configmaps"))
    calls = len(rig.kube.calls)
    if previously_cancelling:
        # Existing ledgers may already contain the old cancellation dead end.
        with rig.store.transaction():
            rig.store.db.execute("UPDATE remote_attempts SET state='cancelling',cancelled_at=created_at WHERE attempt_id=?",
                                 (attempt["attempt_id"],))
        cancelled = rig.executor.reconcile(attempt["attempt_id"])
    else:
        cancelled = rig.executor.cancel(attempt["attempt_id"])
    assert cancelled["state"] == "cancelled" and cancelled["cleanup_complete"] and cancelled["objects_cleaned"]
    assert cancelled["cancelled_at"] and cancelled["finished_at"] and cancelled["cleanup_at"]
    assert not rig.store.list(unreclaimed_only=True)
    assert len(rig.kube.calls) == calls  # No remote writes ever started; API availability is irrelevant.
    assert rig.executor.cancel(attempt["attempt_id"]) == cancelled
    with pytest.raises(AttemptFenced, match="cannot be submitted"):
        rig.store.submission_started(attempt["attempt_id"])
    rig.kube.save("nodes", {"metadata": {"name": "gpu-node", "labels": {
        **gpu.node_selector, "nvidia.com/gpu.memory": "40960", "nvidia.com/gpu.count": "1"}},
        "status": {"capacity": {"nvidia.com/gpu": "1"}, "allocatable": {"nvidia.com/gpu": "1"},
                   "conditions": [{"type": "Ready", "status": "True"}]}})
    retried = submit(rig, profile_id=profile.id, retry=True)
    assert retried["fencing_token"] > attempt["fencing_token"] and retried["state"] == "submitted"


def test_lost_create_response_attaches_to_the_matching_accepted_job(rig, monkeypatch):
    created = []
    create_job = rig.client.create_job

    def lose_reply(manifest):
        created.append(create_job(manifest)["metadata"]["uid"])
        raise ClusterUnavailable("CREATE response lost")

    monkeypatch.setattr(rig.client, "create_job", lose_reply)
    attempt = submit(rig)
    assert attempt["state"] == "submitted" and created == [attempt["job_uid"]]
    assert submit(rig)["attempt_id"] == attempt["attempt_id"]
    assert len(created) == len(rig.store.list()) == 1


@pytest.mark.parametrize("failure", ["create_config_map", "lost_config_reply"])
def test_cancel_after_partial_input_creation_can_release_before_object_gc(rig, monkeypatch, failure):
    def unavailable(*_, **kwargs):
        raise ClusterUnavailable("input preparation interrupted")

    with monkeypatch.context() as patch:
        create = rig.client.create_config_map
        if failure == "lost_config_reply":
            patch.setattr(rig.client, "create_config_map", lambda manifest: unavailable(create(manifest)))
        else:
            def refused(_):
                raise KubernetesError("POST", "configmaps", 403)

            patch.setattr(rig.client, "create_config_map", refused)
        patch.setattr(rig.client, "create_job", lambda _: pytest.fail("Job was never authorized"))
        with pytest.raises(ClusterUnavailable, match="403" if failure == "create_config_map" else "input preparation interrupted"):
            submit(rig)
    attempt, = rig.store.list()
    key = attempt["attempt_id"]
    inputs = [*rig.kube.objects["secrets"].values(), *rig.kube.objects["configmaps"].values()]
    assert len(inputs) == (1 if failure == "create_config_map" else 2)
    cancelled = rig.executor.cancel(key)
    assert cancelled["state"] == "cancelled" and cancelled["cleanup_complete"]
    assert cancelled["submitted_at"] is None and not cancelled["objects_cleaned"]
    assert [a["attempt_id"] for a in rig.store.list(unreclaimed_only=True)] == [key]
    assert not rig.kube.objects["jobs"]
    with monkeypatch.context() as patch:
        patch.setattr(rig.client, "delete_secret", unavailable)
        with pytest.raises(ClusterUnavailable, match="input preparation interrupted"):
            rig.executor.reconcile(key)
    assert not rig.store.get(key)["objects_cleaned"]
    retried = submit(rig, retry=True)
    assert retried["state"] == "submitted" and retried["attempt_id"] != key
    assert rig.executor.reconcile(key)["objects_cleaned"]
    deletes = {json.loads(req.content)["preconditions"]["uid"] for req in rig.kube.calls if req.method == "DELETE"}
    assert deletes == {item["metadata"]["uid"] for item in inputs}
    assert list(rig.kube.objects["jobs"]) == [retried["job_name"]]
    assert [a["attempt_id"] for a in rig.store.list(unreclaimed_only=True)] == [retried["attempt_id"]]


@pytest.mark.parametrize(("operation", "kind"), [("create_secret", "Secret"), ("create_config_map", "ConfigMap")])
def test_input_outcome_unknown_at_restart_keeps_gc_pending_after_404(rig, monkeypatch, operation, kind):
    delayed = []
    post = getattr(rig.client, operation)

    def lose_reply(manifest):
        delayed.append(manifest)
        raise KubernetesTransportUnavailable("POST outcome unknown")

    with monkeypatch.context() as patch:
        patch.setattr(rig.client, operation, lose_reply)
        with pytest.raises(KubernetesTransportUnavailable):
            submit(rig)
    attempt, = rig.store.list()
    key = attempt["attempt_id"]
    assert not rig.kube.objects["jobs"]
    rig.store.close()
    reopened = AttemptStore(rig.store.directory)
    try:
        executor = ClusterExecutor(reopened, rig.client, rig.config)
        assert executor.cancel(key)["cleanup_complete"]
        for _ in range(2):
            observed = executor.reconcile(key)
            assert not observed["objects_cleaned"]
            assert kind in observed["pending_reason"]
            assert not any(req.method == "POST" and req.url.path.endswith("/jobs") for req in rig.kube.calls)
        assert len(delayed) == 1
        late = post(delayed[0])
        assert executor.reconcile(key)["objects_cleaned"]
        assert any(req.method == "DELETE" and json.loads(req.content)["preconditions"]["uid"] == late["metadata"]["uid"]
                   for req in rig.kube.calls)
        assert not reopened.list(unreclaimed_only=True)
    finally:
        reopened.close()


@pytest.mark.parametrize("fault", ["disconnected", "refused", "timeout", "server", "invalid"])
def test_only_definitive_failures_allow_reissuing_an_input(rig, monkeypatch, fault):
    calls = []

    def fail(manifest):
        calls.append(manifest)
        if fault == "disconnected":
            raise KubernetesTransportUnavailable("not connected") from httpx.ConnectTimeout("connect")
        if fault == "invalid":
            raise ClusterUnavailable("invalid reply")
        raise KubernetesError("POST", "secrets", {"refused": 403, "timeout": 408, "server": 503}[fault])

    with monkeypatch.context() as patch:
        patch.setattr(rig.client, "create_secret", fail)
        with pytest.raises(ClusterUnavailable):
            submit(rig)
    attempt, = rig.store.list()
    key = attempt["attempt_id"]
    if fault in {"disconnected", "refused"}:
        assert rig.executor.dispatch_attempt(key)["job_uid"]
    else:
        with pytest.raises(ClusterUnavailable, match="previous Secret"):
            rig.executor.dispatch_attempt(key)
        assert not rig.kube.objects["secrets"] and not rig.kube.objects["jobs"]
        late = rig.client.create_secret(calls[0])
        assert rig.executor.dispatch_attempt(key)["job_uid"]
        assert rig.client.get_secret(late["metadata"]["name"])["metadata"]["uid"] == late["metadata"]["uid"]
    assert len(rig.kube.objects["jobs"]) == len(rig.kube.objects["secrets"]) == 1


def test_legacy_sqlite_input_tracking_upgrades_without_authorizing_a_job(rig):
    attempt = submit(rig)
    rig.store.db.execute("ALTER TABLE remote_attempts DROP COLUMN pending_input")
    rig.store.close()
    upgraded = AttemptStore(rig.store.directory)
    try:
        observed = upgraded.get(attempt["attempt_id"])
        assert observed == attempt
        assert upgraded.db.execute("SELECT pending_input FROM remote_attempts").fetchone()[0] is None
        assert "pending_input" not in observed
    finally:
        upgraded.close()


def test_cancelled_input_cleanup_refuses_a_foreign_object(rig, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(rig.client, "create_config_map", lambda _: None)
        with pytest.raises(ClusterUnavailable, match="input creation"):
            submit(rig)
    attempt, = rig.store.list()
    key = attempt["attempt_id"]
    rig.executor.cancel(key)
    secret, = rig.kube.objects["secrets"].values()
    secret["metadata"]["labels"]["execution.sim-platform.io/attempt"] = "another-attempt"
    with pytest.raises(AttemptFenced, match="durable attempt identity"):
        rig.executor.reconcile(key)
    assert not rig.store.get(key)["objects_cleaned"]
    assert not any(req.method == "DELETE" for req in rig.kube.calls)


@pytest.mark.parametrize("path", ["dispatch", "reconcile", "grant"])
def test_job_not_issued_by_controller_cannot_acquire_attempt(rig, path):
    request = rig.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=rig.profile.id)
    attempt = rig.store.create(scope="tests", run_id="unissued", namespace="tests", request=request)
    key = attempt["attempt_id"]
    job = rig.kube.save("jobs", rig.executor._manifest(attempt))
    pod = rig.kube.pod(job)
    with pytest.raises(AttemptFenced, match="not authorized"):
        if path == "dispatch":
            rig.executor.dispatch_attempt(key)
        elif path == "reconcile":
            rig.executor.reconcile(key)
        else:
            start(rig, attempt, pod)
    current = rig.store.get(key)
    assert current["submitted_at"] is None and current["job_uid"] is None and current["pod_uid"] is None
    assert not any(req.method == "POST" for req in rig.kube.calls)


def test_cancel_in_flight_input_defers_gc_and_blocks_job(rig, monkeypatch):
    original = rig.client.create_config_map

    def cancel_then_create(manifest):
        attempt, = rig.store.list()
        key = attempt["attempt_id"]
        assert rig.executor.cancel(key)["cleanup_complete"]
        assert not rig.executor.reconcile(key)["objects_cleaned"]
        assert not any(req.method == "DELETE" for req in rig.kube.calls)
        return original(manifest)

    monkeypatch.setattr(rig.client, "create_config_map", cancel_then_create)
    with pytest.raises(AttemptFenced):
        submit(rig)
    assert not rig.kube.objects["jobs"]
    attempt, = rig.store.list(unreclaimed_only=True)
    assert rig.executor.reconcile(attempt["attempt_id"])["objects_cleaned"]
    for kind in ("secrets", "configmaps"):
        obj, = rig.kube.objects[kind].values()
        assert obj["metadata"]["deletionTimestamp"]


def test_cancel_after_uncertain_create_still_requires_remote_termination(rig, monkeypatch):
    def uncertain_create(_manifest):
        raise ClusterUnavailable("CREATE response lost")
    monkeypatch.setattr(rig.client, "create_job", uncertain_create)
    with pytest.raises(ClusterUnavailable, match="response lost"):
        submit(rig)
    attempt = rig.store.list()[0]
    assert attempt["state"] == "submitting" and attempt["submitted_at"] is not None
    assert attempt["job_uid"] is None and attempt["pod_uid"] is None
    assert rig.executor.cancel(attempt["attempt_id"])["state"] == "cancelling"
    reconciled = rig.executor.reconcile(attempt["attempt_id"])
    assert not reconciled["cleanup_complete"] and not reconciled["objects_cleaned"]
    assert "termination is unproven" in reconciled["pending_reason"]
    with pytest.raises(AttemptConflict, match="no confirmed remote cleanup"):
        submit(rig, retry=True)


def test_result_is_fenced_immutable_and_cleanup_waits_for_terminal_pod(rig):
    attempt = submit(rig)
    running, auth, pod = start(rig, attempt)
    published = rig.executor.publish(attempt["attempt_id"], result={"status": "succeeded", "value": 4, "cleanup_complete": True}, **auth)
    assert published["state"] == "succeeded" and not published["cleanup_complete"]
    with pytest.raises(AttemptFenced, match="different immutable"):
        rig.executor.publish(attempt["attempt_id"], result={"status": "succeeded", "value": 5, "cleanup_complete": True}, **auth)
    with pytest.raises(AttemptConflict, match="cleanup"):
        submit(rig, retry=True)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
    # A terminal Job condition alone is insufficient while its Pod is live.
    assert not rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [{"state": {"terminated": {"exitCode": 0}}}]}
    rig.kube.save("pods", pod)
    assert rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]


def test_node_loss_or_successful_delete_does_not_release_or_allow_retry(rig):
    attempt = submit(rig)
    _, auth, pod = start(rig, attempt)
    rig.executor.cancel(attempt["attempt_id"])
    rig.kube.objects["pods"].pop(pod["metadata"]["name"])
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    job["metadata"]["finalizers"].remove("foregroundDeletion")
    value = rig.executor.reconcile(attempt["attempt_id"])
    assert not value["cleanup_complete"] and "termination" in value["pending_reason"]
    with pytest.raises(AttemptConflict):
        submit(rig, retry=True)
    rig.kube.objects["jobs"].clear()
    assert not rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]
    assert len([call for call in rig.kube.calls if call.method == "POST" and call.url.path.endswith("/jobs")]) == 1


@pytest.mark.parametrize("section", ["pod", "containers", "initContainers"])
def test_unregistered_device_claims_are_not_part_of_worker_reservations(rig, section):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    spec = pod["spec"]
    if section == "pod":
        spec["resourceClaims"] = [{"name": "gpu", "resourceClaimName": "another-device"}]
    else:
        spec[section][0]["resources"]["claims"] = [{"name": "gpu"}]
    with pytest.raises(AttemptFenced, match="device claims"):
        start(rig, attempt, pod)


@pytest.mark.parametrize("section,field,value", [
    ("pod", "resources", {"requests": {"cpu": "2"}}),
    ("containers", "args", ["--extra"]),
    ("containers", "envFrom", [{"configMapRef": {"name": "unplanned"}}]),
    ("containers", "workingDir", "/elsewhere"),
    ("containers", "lifecycle", {"postStart": {"exec": {"command": ["extra"]}}}),
    ("containers", "livenessProbe", {"exec": {"command": ["extra"]}}),
    ("initContainers", "args", ["unplanned"]),
    ("initContainers", "restartPolicy", "Always"),
    ("initContainers", "restartPolicyRules", [{"action": "Restart"}]),
    ("initContainers", "envFrom", [{"prefix": "EXTRA", "configMapRef": {"name": "extra"}}]),
])
def test_pod_must_match_the_frozen_startup_and_resource_contract(rig, section, field, value):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    spec = pod["spec"]
    changed = spec if section == "pod" else spec[section][0]
    changed[field] = value
    with pytest.raises(AttemptFenced, match="frozen"):
        start(rig, attempt, pod)
    assert not rig.store.get(attempt["attempt_id"])["pod_uid"]
    del changed[field]
    spec["resources"] = {}
    for container in (*spec["containers"], *spec["initContainers"]):
        container.update(envFrom=[], args=[], workingDir="")
    assert start(rig, attempt, pod)[0]["accepted"]


def test_pod_mutated_resource_or_unbounded_cgroup_cannot_start(rig):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["spec"]["containers"][0]["resources"]["limits"]["memory"] = "1Gi"
    with pytest.raises(AttemptFenced, match="resources differ"):
        start(rig, attempt, pod)
    pod["spec"]["containers"][0]["resources"]["limits"]["memory"] = "512Mi"
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": None,
        "memory_limit_mib": 512, "gpu_devices": [], "cuda_visible_uuids": [], "image_digest": rig.profile.image}
    with pytest.raises(AttemptFenced, match="non-finite"):
        start(rig, attempt, pod, evidence)


def test_authentication_and_latest_progress_survive_in_ledger(rig):
    attempt = submit(rig)
    _, auth, _ = start(rig, attempt)
    with pytest.raises(AttemptFenced):
        rig.executor.heartbeat(attempt["attempt_id"], **{**auth, "fencing_token": auth["fencing_token"] + 1})
    rig.executor.heartbeat(attempt["attempt_id"], evidence={"phase": "evaluating", "completed": 2}, **auth)
    assert rig.store.get(attempt["attempt_id"])["progress"]["completed"] == 2
    with pytest.raises(AttemptConflict, match="Another controller"):
        AttemptStore(rig.store.directory)


def test_gpu_replication_and_insufficient_actual_vram_are_rejected(rig):
    gpu = GPUClass("a100", "NVIDIA-A100", 40960, {"nvidia.com/gpu.product": "NVIDIA-A100",
        "execution.sim-platform.io/gpu-sharing": "exclusive"})
    profile = ClusterProfile("gpu-test", rig.profile.image, ("cpu.probe",), Resources(1, 512, 32768, 1024), gpu_class=gpu)
    rig.config.profiles[profile.id] = profile
    labels = {**gpu.node_selector, "nvidia.com/gpu.memory": "40960", "nvidia.com/gpu.count": "2",
              "nvidia.com/gpu.replicas": "2"}
    node = rig.kube.save("nodes", {"metadata": {"name": "worker-node", "labels": labels},
                                   "status": {"capacity": {"nvidia.com/gpu": "4"},
                                              "allocatable": {"nvidia.com/gpu": "2"},
                                              "conditions": [{"type": "Ready", "status": "True"}]}})
    with pytest.raises(ClusterUnavailable, match="shared"):
        submit(rig, profile_id="gpu-test")
    assert not rig.kube.objects["jobs"]
    node["metadata"]["labels"]["nvidia.com/gpu.replicas"] = "1"
    node["status"]["capacity"]["nvidia.com/gpu"] = "2"
    attempt = submit(rig, profile_id="gpu-test")
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    assert job["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["nvidia.com/gpu"] == "1"
    assert "nvidia.com/gpu" not in job["spec"]["template"]["spec"]["initContainers"][0]["resources"]["limits"]
    pod = job["spec"]["template"]["spec"]
    assert {"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT", "value": "1"} in pod["containers"][0]["env"]
    assert all(entry["name"] != "SIM_PLATFORM_CONTAINER_GPU_COUNT" for entry in pod["initContainers"][0]["env"])
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": 1,
        "memory_limit_mib": 512, "image_digest": profile.image,
        "gpu_devices": [{"uuid": "GPU-10203040-abcd-4567-8000-0123456789ab", "memory_total_mib": 24576, "memory_free_mib": 24000}],
        "cuda_visible_uuids": ["GPU-10203040-abcd-4567-8000-0123456789ab"]}
    with pytest.raises(AttemptFenced, match="insufficient VRAM"):
        start(rig, attempt, evidence=evidence)


@pytest.mark.parametrize("change", ["removed", "changed"])
def test_split_protocol_cannot_grant_an_unpinned_gpu_pool(rig, change):
    from local_platform.cluster_execution.protocol import AttemptProtocol

    attempt, _, pod, data = gpu_submission(rig, split=True)
    key = attempt["attempt_id"]
    profile_id = attempt["envelope"]["profile_id"]
    profile = rig.config.profiles.pop(profile_id)
    if change == "changed":
        rig.config.profiles[profile_id] = replace(profile, gpu_class=replace(profile.gpu_class, memory_mib=4096))
    with pytest.raises(AttemptFenced, match="Frozen GPU"):
        AttemptProtocol(rig.store, rig.config).start_worker(
            key, fencing_token=attempt["fencing_token"], pod_uid=pod["metadata"]["uid"],
            token=rig.store.worker_token(key), evidence=data)
    assert rig.store.get(key)["bootstrap"] is None


def test_exclusive_single_measures_the_frozen_pool_size_before_grant(rig):
    attempt, _, pod, data = gpu_submission(rig)
    device = data["gpu_devices"][0]
    device["memory_total_mib"] = device["memory_free_mib"] = 8191
    with pytest.raises(AttemptFenced, match="GPU"):
        start(rig, attempt, pod, data)
    assert rig.store.get(attempt["attempt_id"])["bootstrap"] is None
    device["memory_total_mib"] = 8192
    assert start(rig, attempt, pod, data)[0]["accepted"]


def gpu_submission(rig, split=False):
    gpu = GPUClass("render", "fixture", 8192, {"nvidia.com/gpu.product": "fixture",
        "execution.sim-platform.io/gpu-sharing": "exclusive"})
    profile = replace(rig.profile, resources=Resources(1, 512, 4096, 1024), gpu_class=gpu)
    rig.config.profiles[profile.id] = profile
    if split:
        rig.executor.configuration = replace(rig.config, callback_url="https://api/internal/v1")
    for name in ("other-node", "worker-node"):
        rig.kube.save("nodes", {"metadata": {"name": name, "labels": {
            **gpu.node_selector, "nvidia.com/gpu.memory": "8192", "nvidia.com/gpu.count": "1"}},
            "status": {"capacity": {"nvidia.com/gpu": "1"}, "allocatable": {"nvidia.com/gpu": "1"},
                       "conditions": [{"type": "Ready", "status": "True"}]}})
    attempt = submit(rig)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    pod = rig.kube.pod(job)
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 1, "cpu_quota_slots": 1,
                "memory_limit_mib": 512, "image_digest": profile.image, "cuda_visible_uuids": ["GPU-10203040-abcd-4567-8000-0123456789ab"],
                "gpu_devices": [{"uuid": "GPU-10203040-abcd-4567-8000-0123456789ab", "memory_total_mib": 8192, "memory_free_mib": 8192}]}
    return attempt, job, pod, evidence


@pytest.mark.parametrize("field,value", [
    ("parallelism", 2), ("completions", 2), ("backoffLimit", 1), ("activeDeadlineSeconds", 99999),
    ("parallelism", True), ("suspend", True), ("completionMode", "Indexed"), ("podFailurePolicy", {"rules": []}),
])
def test_gpu_job_drift_prevents_first_grant_but_preserves_cleanup(rig, field, value):
    attempt, job, pod, evidence = gpu_submission(rig)
    key = attempt["attempt_id"]
    job["spec"][field] = value
    with pytest.raises(AttemptFenced, match="GPU Job"):
        start(rig, attempt, pod, evidence)
    assert rig.store.get(key)["pod_uid"] is None
    assert rig.executor.cancel(key)["state"] == "cancelling"
    assert not rig.executor.reconcile(key)["cleanup_complete"]
    pod["status"] = {"phase": "Failed", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 143}}}]}
    job["metadata"]["finalizers"].remove("foregroundDeletion")
    assert rig.executor.reconcile(key)["cleanup_complete"]


def test_unconfirmed_gpu_sibling_must_exit_before_first_grant(rig, request):
    attempt, job, pod, evidence = gpu_submission(rig)
    second = rig.kube.pod(job, "replacement")
    key = attempt["attempt_id"]
    with pytest.raises(AttemptFenced, match="multiple GPU Pods"):
        start(rig, attempt, pod, evidence)
    assert {p["uid"] for p in rig.store.pods(key)} == {p["metadata"]["uid"] for p in (pod, second)}
    # Losing one child from a list across controller restarts is not proof of exit.
    rig.store.close()
    rig.store = AttemptStore(rig.store.directory)
    request.addfinalizer(rig.store.close)
    rig.executor = ClusterExecutor(rig.store, rig.client, rig.config)
    rig.kube.objects["pods"].pop("replacement")
    with pytest.raises(AttemptFenced, match="multiple GPU Pods"):
        start(rig, attempt, pod, evidence)
    rig.kube.objects["pods"]["replacement"] = second
    second["status"] = {"phase": "Failed", "reason": "NodeLost"}
    assert not rig.executor.reconcile(key)["cleanup_complete"]
    with pytest.raises(AttemptFenced, match="multiple GPU Pods"):
        start(rig, attempt, pod, evidence)
    second["status"] = {"phase": "Failed", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 1}}}]}
    rig.executor.reconcile(key)
    assert start(rig, attempt, pod, evidence)[0]["state"] == "running"


@pytest.mark.parametrize("change", ["duplicate", "job", "finishing", "job_uid", "request"])
def test_split_gpu_callback_revokes_stale_observation_before_first_grant(rig, change, monkeypatch):
    attempt, job, pod, _ = gpu_submission(rig, split=True)
    key = attempt["attempt_id"]
    seen, valid = [], []
    observe = rig.store.observe_pod

    def record(identifier, item, *, eligible=False):
        seen.append((item["metadata"]["uid"], eligible))
        return observe(identifier, item, eligible=eligible)

    monkeypatch.setattr(rig.store, "observe_pod", record)
    monkeypatch.setattr(rig.store, "invalidate_absent_pods", lambda _, live: valid.append(live), raising=False)
    rig.executor.reconcile(key)
    assert valid == [[pod["metadata"]["uid"]]] and seen == [(pod["metadata"]["uid"], True)]
    seen.clear()
    if change in {"job_uid", "request"}:
        if change == "job_uid":
            job["metadata"]["uid"] = "replacement"
        else:
            job["metadata"]["annotations"]["execution.sim-platform.io/request-sha256"] = "bad"
        with pytest.raises(AttemptFenced):
            rig.executor.reconcile(key)
        assert valid[-1] == [] and not seen
        return
    if change == "duplicate":
        rig.kube.pod(job, "replacement", phase="Pending")
    elif change == "finishing":
        job["status"] = {"conditions": [{"type": "FailureTarget", "status": "True"}]}
    else:
        job["spec"]["parallelism"] = 2
    blocked = rig.executor.reconcile(key)
    assert valid[-1] == [] and seen and not any(active for _, active in seen)
    assert "GPU" in blocked["pending_reason"] and blocked["pod_uid"] is None


@pytest.mark.parametrize("split", [False, True])
def test_gpu_grant_requires_the_assigned_node_to_match_even_with_a_healthy_peer(rig, split):
    from unittest.mock import patch

    attempt, job, pod, evidence = gpu_submission(rig, split=split)
    assigned = rig.kube.objects["nodes"]["worker-node"]
    key = "execution.sim-platform.io/gpu-sharing"
    assigned["metadata"]["labels"][key] = "shared"
    with patch.object(rig.store, "observe_pod", wraps=rig.store.observe_pod) as observe:
        with pytest.raises(ClusterUnavailable, match="Assigned"):
            if split:
                rig.executor._observe_for_callback(attempt, job, pod)
            else:
                start(rig, attempt, pod, evidence)
        if split:
            observe.assert_called_once_with(attempt["attempt_id"], pod)
        else:
            observe.assert_not_called()
    assert rig.store.get(attempt["attempt_id"])["pod_uid"] is None
    assigned["metadata"]["labels"][key] = "exclusive"
    if split:
        with patch.object(rig.store, "observe_pod") as observe:
            rig.executor._observe_for_callback(attempt, job, pod)
            observe.assert_called_once_with(attempt["attempt_id"], pod, eligible=True)
    else:
        start(rig, attempt, pod, evidence)
        assert rig.store.get(attempt["attempt_id"])["pod_uid"] == pod["metadata"]["uid"]


def test_configuration_rejects_unpinned_image_and_shared_gpu(rig):
    with pytest.raises(ValueError, match="pinned"):
        ClusterProfile("bad", "python:latest", ("cpu.probe",), rig.profile.resources)
    with pytest.raises(ValueError, match="exclusive"):
        GPUClass("bad", "NVIDIA-A100", 40000, {}, sharing="timeslicing")


@pytest.mark.parametrize(("node", "deleting", "terminal"), [(None, True, True), ("assigned", True, False), (None, False, False)])
def test_reclamation_of_unscheduled_paired_pod(rig, node, deleting, terminal):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]], phase="Failed")
    pod["spec"]["containers"] = [{"name": "worker"}, {"name": "policy"}]
    pod["spec"].pop("nodeName", None)
    if node:
        pod["spec"]["nodeName"] = node
    if deleting:
        pod["metadata"]["deletionTimestamp"] = "2026-11-29T00:18:13Z"
    pod["status"] = {"phase": "Failed", "conditions": [
        {"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]}
    assert rig.store.observe_pod(attempt["attempt_id"], pod) is terminal


@pytest.mark.parametrize("reason,terminal", [("OutOfcpu", True), ("UnexpectedAdmissionError", True), ("NodeLost", False)])
def test_bound_paired_pod_rejected_before_container_creation(rig, reason, terminal):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]], phase="Failed")
    pod["spec"].update(nodeName="assigned", containers=[{"name": "worker"}, {"name": "policy"}])
    pod["status"] = {"phase": "Failed", "reason": reason}
    assert rig.store.observe_pod(attempt["attempt_id"], pod) is terminal


def test_failed_initializer_proves_main_worker_never_started(rig):
    attempt = submit(rig)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    pod = rig.kube.pod(job, phase="Failed")
    pod["status"] = {"phase": "Failed", "initContainerStatuses": [{"name": "prepare-attempt-output",
        "state": {"terminated": {"exitCode": 1, "reason": "Error", "message": "Permission denied: output PVC"}}}],
        "containerStatuses": [{"name": "worker", "ready": False, "started": False,
                               "state": {"waiting": {"reason": "PodInitializing"}}}]}
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    value = rig.executor.reconcile(attempt["attempt_id"])
    assert value["state"] == "failed" and value["cleanup_complete"]
    assert "Permission denied" in value["last_error"]


@pytest.mark.parametrize("observed", ["single-waiting", "both-waiting", "missing-exit", "unknown-exit", "duplicate"])
def test_cancelled_owner_needs_both_container_exits_even_after_reported_init_failure(rig, observed):
    attempt = submit(rig)
    key = attempt["attempt_id"]
    _, _, pod = start(rig, attempt)
    pod["spec"]["containers"].append({"name": "simulator"})
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    assert rig.executor.cancel(key)["state"] == "cancelling"
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    waiting = {"state": {"waiting": {"reason": "PodInitializing"}}}
    worker = {"name": "worker", "state": {"terminated": {"exitCode": 1}}}
    peer = {"name": "simulator", "state": {"terminated": {"exitCode": 0}}}
    statuses = {
        "single-waiting": [{"name": "worker", **waiting}],
        "both-waiting": [{"name": "worker", **waiting}, {"name": "simulator", **waiting}],
        "missing-exit": [worker, {"name": "simulator", "state": {"terminated": {}}}],
        "unknown-exit": [worker, {"name": "simulator", "state": {"terminated": {
            "exitCode": 137, "reason": "ContainerStatusUnknown"}}}],
        "duplicate": [worker, worker, peer],
    }
    pod["status"] = {"phase": "Failed", "initContainerStatuses": [
        {"state": {"terminated": {"exitCode": 1, "reason": "Error"}}}], "containerStatuses": statuses[observed]}
    held = rig.executor.reconcile(key)
    assert held["state"] == "cancelling" and not held["cleanup_complete"]
    assert POD_FINALIZER in pod["metadata"]["finalizers"]
    with pytest.raises(AttemptConflict, match="cleanup"):
        submit(rig, retry=True)
    pod["status"] = {"phase": "Failed", "containerStatuses": [peer, worker]}
    released = rig.executor.reconcile(key)
    assert released["state"] == "cancelled" and released["cleanup_complete"]
    assert POD_FINALIZER not in rig.kube.objects["pods"][pod["metadata"]["name"]]["metadata"]["finalizers"]


@pytest.mark.parametrize("reason", ["ContainerStatusUnknown", "NodeLost"])
def test_unknown_initializer_exit_cannot_prove_containers_never_ran(rig, reason):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["spec"]["containers"].append({"name": "simulator"})
    pod["status"] = {"phase": "Failed", "initContainerStatuses": [
        {"state": {"terminated": {"exitCode": 137, "reason": reason}}}],
        "containerStatuses": [{"name": "worker", "state": {"waiting": {"reason": "PodInitializing"}}}]}
    assert not rig.store.observe_pod(attempt["attempt_id"], pod)


def test_frozen_companion_still_counts_when_missing_from_the_observed_spec(rig, monkeypatch):
    manifest = rig.executor._manifest

    def paired(attempt):
        document = manifest(attempt)
        containers = document["spec"]["template"]["spec"]["containers"]
        if len(containers) == 1:
            containers.append({"name": "simulator"})
        return document

    with monkeypatch.context() as patch:
        patch.setattr(rig.executor, "_manifest", paired)
        attempt = submit(rig)
    key = attempt["attempt_id"]
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    assert pod["spec"]["containers"].pop()["name"] == "simulator"
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 0}}}]}
    assert not rig.store.observe_pod(key, pod)
    pod["status"]["containerStatuses"].append({"name": "simulator", "state": {"terminated": {"exitCode": 0}}})
    assert rig.store.observe_pod(key, pod)


@pytest.mark.parametrize("prior", [
    {"phase": "Running"},
    {"phase": "Pending", "containerStatuses": [{"containerID": "containerd://one"}]},
    {"phase": "Pending", "containerStatuses": [{"started": True}]},
    {"phase": "Pending", "containerStatuses": [{"ready": True}]},
    {"phase": "Pending", "containerStatuses": [{"state": {"running": {}}}]},
    {"phase": "Pending", "containerStatuses": [{"lastState": {"terminated": {"exitCode": 1}}}]},
    {"phase": "Pending", "containerStatuses": [{"restartCount": 1}]},
    {"phase": "Failed", "containerStatuses": [{"name": "worker", "state": {"terminated": {"exitCode": 1}}}]},
    {"phase": "Failed", "reason": "NodeLost"},
])
def test_unclaimed_pair_keeps_start_evidence_across_partial_failures_and_restart(rig, prior):
    attempt = submit(rig)
    key = attempt["attempt_id"]
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["spec"]["containers"].append({"name": "policy"})
    pod["status"] = prior
    assert not rig.store.observe_pod(key, pod)
    assert rig.store.get(key)["pod_uid"] is None
    pod["status"] = {"phase": "Failed", "reason": "OutOfcpu"}
    assert not rig.store.observe_pod(key, pod)
    rig.store.close()
    reopened = AttemptStore(rig.store.directory)
    try:
        assert not reopened.observe_pod(key, pod)
        assert reopened.pods(key)[0]["phase"] == "Failed"
        pod["status"] = {"phase": "Failed", "initContainerStatuses": [
            {"name": "prepare", "state": {"terminated": {"exitCode": 1}}}]}
        assert not reopened.observe_pod(key, pod)
        with pytest.raises(AttemptConflict):
            reopened.mark_reclaimed(key)
        pod["status"] = {"phase": "Failed", "containerStatuses": [
            {"name": name, "state": {"terminated": {"exitCode": 2}}} for name in ("worker", "policy")]}
        assert reopened.observe_pod(key, pod)
        assert reopened.mark_reclaimed(key)["cleanup_complete"]
    finally:
        reopened.close()


def test_repeated_admission_rejection_cannot_release_a_previously_running_duplicate(rig):
    attempt = submit(rig)
    key = attempt["attempt_id"]
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    _, _, owner = start(rig, attempt)
    peer = rig.kube.pod(job, name="duplicate")
    assert not rig.executor.reconcile(key)["cleanup_complete"]
    assert rig.executor.cancel(key)["state"] == "cancelling"
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    owner["status"] = {"phase": "Failed", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 143}}}]}
    peer["status"] = {"phase": "Failed", "reason": "OutOfcpu"}
    for _ in range(3):
        assert not rig.executor.reconcile(key)["cleanup_complete"]
        assert POD_FINALIZER in rig.kube.objects["pods"]["duplicate"]["metadata"]["finalizers"]
    with pytest.raises(AttemptConflict, match="cleanup"):
        submit(rig, retry=True)
    peer["status"] = owner["status"]
    assert rig.executor.reconcile(key)["cleanup_complete"]
    assert POD_FINALIZER not in rig.kube.objects["pods"]["duplicate"]["metadata"]["finalizers"]


def test_another_never_started_uid_can_still_be_reclaimed(rig):
    attempt = submit(rig)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    key = attempt["attempt_id"]
    assert not rig.store.observe_pod(key, rig.kube.pod(job))
    other = rig.kube.pod(job, name="other")
    other["status"] = {"phase": "Pending", "containerStatuses": [
        {"started": False, "restartCount": 0, "state": {"waiting": {"reason": "PodInitializing"}}}]}
    assert not rig.store.observe_pod(key, other)
    other["status"] = {"phase": "Failed", "reason": "OutOfcpu"}
    assert rig.store.observe_pod(key, other)
    assert rig.store.observe_pod(key, other)
    assert sum(p["terminal"] for p in rig.store.pods(key)) == 1


def test_sqlite_upgrade_does_not_infer_a_clean_history_from_a_legacy_failed_phase(rig):
    attempt = submit(rig)
    key = attempt["attempt_id"]
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["status"] = {"phase": "Failed"}
    assert not rig.store.observe_pod(key, pod)
    rig.store.db.execute("ALTER TABLE remote_pods DROP COLUMN requires_exit")
    rig.store.close()
    reopened = AttemptStore(rig.store.directory)
    try:
        pod["status"] = {"phase": "Failed", "reason": "UnexpectedAdmissionError"}
        assert not reopened.observe_pod(key, pod)
        pod["status"] = {"phase": "Failed", "containerStatuses": [
            {"name": "worker", "state": {"terminated": {"exitCode": 137}}}]}
        assert reopened.observe_pod(key, pod)
        assert reopened.pods(key)[0]["requires_exit"] == 1
    finally:
        reopened.close()


def test_unexplained_failure_is_not_an_exit_even_before_worker_start(rig):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["status"] = {"phase": "Failed"}
    assert not rig.store.observe_pod(attempt["attempt_id"], pod)


def test_profile_uid_gid_are_shared_by_initializer_and_worker(rig):
    from dataclasses import replace
    profile = replace(rig.profile, run_as_user=1000, run_as_group=1000, fs_group=1000)
    rig.config.profiles[profile.id] = profile
    attempt = submit(rig)
    spec = rig.kube.objects["jobs"][attempt["job_name"]]["spec"]["template"]["spec"]
    assert spec["securityContext"] == {"runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000}
    assert "runAsUser" not in spec["initContainers"][0]["securityContext"]
    assert "runAsUser" not in spec["containers"][0]["securityContext"]


def test_profile_command_cannot_bypass_worker_start_fencing(rig):
    from dataclasses import replace
    with pytest.raises(ValueError, match="fenced worker"):
        replace(rig.profile, command=("sh", "-c", "run-native-work"))
    with pytest.raises(ValueError, match="fenced worker"):
        replace(rig.profile, command=("python", "-m", "local_platform.cluster_execution.worker"))
    selected = replace(rig.profile, command=("/opt/runtime/bin/python", "-m", "local_platform.cluster_pod"))
    assert selected.command[0] == "/opt/runtime/bin/python"


def test_profile_upgrade_preserves_old_manifest_and_allows_reclamation(rig):
    from dataclasses import replace
    attempt = submit(rig)
    frozen = rig.store.manifest(attempt["attempt_id"])
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    pod = rig.kube.pod(job, phase="Failed")
    pod["status"] = {"phase": "Failed", "initContainerStatuses": [{"state": {"terminated": {"exitCode": 1}}}],
                     "containerStatuses": [{"state": {"waiting": {"reason": "PodInitializing"}}, "started": False}]}
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    rig.config.profiles[rig.profile.id] = replace(rig.profile, run_as_user=1000)
    assert rig.executor._manifest(attempt) == frozen
    assert rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]


def test_kubernetes_client_rotates_tokens_and_uses_uid_preconditions(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("first")
    kube = FakeKubernetes()
    client = KubernetesClient("https://kube.example", "tests", token_path=token_file,
                              client=httpx.Client(transport=kube.transport))
    client.get_job("missing")
    token_file.write_text("second")
    client.get_job("missing")
    assert [call.headers["Authorization"] for call in kube.calls] == ["Bearer first", "Bearer second"]
    kube.save("jobs", {"metadata": {"name": "owned"}})
    with pytest.raises(AttemptConflict):
        client.delete_job("owned", uid="wrong", grace_seconds=30)
    assert kube.calls[-1].url.scheme == "https"
    client.client.close()


def test_worker_import_does_not_load_controller_http_client():
    from pathlib import Path
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    script = """import builtins, sys
sys.path.insert(0, sys.argv[1])
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'httpx' or name.startswith('httpx.'):
        raise AssertionError('Pod worker imported controller-only httpx')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import local_platform.cluster_pod.__main__
assert 'local_platform.cluster_execution.executor' not in sys.modules
"""
    subprocess.run([sys.executable, "-I", "-c", script, str(root)], check=True, timeout=15)


def test_kubernetes_omits_safe_false_defaults_but_not_security_contract(rig):
    attempt = submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    for volume in pod["spec"]["volumes"]:
        pvc = volume.get("persistentVolumeClaim", {})
        if pvc.get("readOnly") is False:
            pvc.pop("readOnly")
    for container in [*pod["spec"]["containers"], *pod["spec"]["initContainers"]]:
        for mount in container["volumeMounts"]:
            if mount.get("readOnly") is False:
                mount.pop("readOnly")
        for variable in container["env"]:
            if variable.get("value") == "":
                variable.pop("value")
    assert start(rig, attempt, pod)[0]["accepted"]
    pod["spec"]["containers"][0]["securityContext"].pop("allowPrivilegeEscalation")
    with pytest.raises(AttemptFenced, match="contract changed"):
        start(rig, attempt, pod)


def test_cleanup_transport_failure_remains_reconcilable_after_process_exit(rig, monkeypatch):
    attempt = submit(rig)
    _, auth, pod = start(rig, attempt)
    rig.executor.publish(attempt["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth)
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [{"state": {"terminated": {"exitCode": 0}}}]}
    original = rig.client.delete_secret
    monkeypatch.setattr(rig.client, "delete_secret", lambda *_a, **_k: (_ for _ in ()).throw(ClusterUnavailable("outage")))
    with pytest.raises(ClusterUnavailable, match="outage"):
        rig.executor.reconcile(attempt["attempt_id"])
    assert rig.store.get(attempt["attempt_id"])["cleanup_complete"]
    assert not rig.store.get(attempt["attempt_id"])["objects_cleaned"]
    assert len(rig.store.list(unreclaimed_only=True)) == 1
    monkeypatch.setattr(rig.client, "delete_secret", original)
    rig.kube.objects["jobs"].clear()
    assert rig.executor.reconcile(attempt["attempt_id"])["objects_cleaned"]
    assert not rig.store.list(unreclaimed_only=True)


def staging_runner(rig, tmp_path, monkeypatch):
    from dataclasses import replace
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    config = replace(rig.config, controller_input_root=str(inputs), controller_output_root=str(tmp_path / "out"))
    monkeypatch.setattr(rig.executor, "configuration", config)
    return RemoteWorkerRunner(rig), inputs


@pytest.fixture
def sealed_attempt(rig, tmp_path, monkeypatch):
    from tests.cluster_execution.sealed_result import sealed_probe_result

    runner, _ = staging_runner(rig, tmp_path, monkeypatch)
    handle = runner.begin("tests", "sealed", "cpu.probe", {}, profile=rig.profile)
    running, auth, pod = start(rig, handle.attempt)
    publication = sealed_probe_result(runner.configuration, running)
    published = rig.executor.publish(handle.attempt_id, result=publication, **auth)
    job = rig.kube.objects["jobs"][running["job_name"]]
    job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
    return handle, pod, published


@pytest.mark.parametrize("outage", ["timeout", "disconnect", 502, 503, 504])
def test_wait_verifies_sealed_result_during_secret_gc_outage(rig, sealed_attempt, tmp_path, monkeypatch, outage):
    handle, pod, published = sealed_attempt
    with pytest.raises(TimeoutError, match="awaiting verified reclamation"):
        handle.wait(timeout=0)
    assert not handle.attempt["cleanup_complete"]
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 0}}}]}
    original = rig.kube.transport.handle_request

    def unavailable(request):
        if request.method == "DELETE" and "/secrets/" in request.url.path:
            if outage == "timeout":
                raise httpx.ReadTimeout("Secret deletion reply lost", request=request)
            if outage == "disconnect":
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)
            return httpx.Response(outage)
        return original(request)

    with monkeypatch.context() as patch:
        patch.setattr(rig.kube.transport, "handle_request", unavailable)
        result = handle.wait(timeout=0)
        assert result.json("result.json") == {"answer": 42}
        assert handle.attempt["cleanup_complete"] and not handle.attempt["objects_cleaned"]
        assert "Object cleanup pending" in handle.attempt["pending_reason"] and handle.attempt["last_error"] is None
        assert [row["attempt_id"] for row in rig.store.list(unreclaimed_only=True)] == [handle.attempt_id]
        with pytest.raises(ClusterUnavailable, match=f"HTTP {outage}" if isinstance(outage, int) else "transport unavailable"):
            rig.executor.reconcile(handle.attempt_id)
        destination = result.copy_file("result.json", tmp_path / "published.json")
        before = destination.stat()
        (result.directory / "result.json").write_bytes(b"{}")
        with pytest.raises(ValueError, match="content differs"):
            handle.wait(timeout=0)
        (result.directory / "result.json").write_bytes(destination.read_bytes())
    [recovered] = rig.executor.reconcile_all()
    assert recovered["objects_cleaned"] and recovered["attempt_id"] == handle.attempt_id
    assert recovered["pending_reason"] is None
    assert recovered["result_sha256"] == published["result_sha256"]
    assert recovered["finished_at"] == published["finished_at"]
    assert not rig.store.list(unreclaimed_only=True)
    with monkeypatch.context() as patch:
        patch.setattr(rig.kube.transport, "handle_request", unavailable)
        handle.wait(timeout=0).copy_file("result.json", destination)
    assert handle.attempt["objects_cleaned"] and handle.attempt["pending_reason"] is None
    assert destination.stat().st_ino == before.st_ino
    def offline(*args, **kwargs):
        from local_platform.cluster_execution.kubernetes import KubernetesTransportUnavailable
        raise KubernetesTransportUnavailable('Job GET transport offline')

    with monkeypatch.context() as patch:
        patch.setattr(rig.client, "get_job", offline)
        with pytest.raises(ClusterUnavailable, match="transport offline"):
            rig.executor.reconcile(handle.attempt_id)
        handle.wait(timeout=0).copy_file("result.json", destination)
    assert len(rig.store.list()) == len(rig.kube.objects["jobs"]) == 1

    envelope = recovered["envelope"]
    rig.executor.submit(recovered["scope"], recovered["run_id"], handler=envelope["handler"],
                        payload=envelope["payload"], profile_id=envelope["profile_id"], retry=True)
    with pytest.raises(AttemptFenced, match="superseded"):
        result.copy_file("result.json", tmp_path / "stale.json")
    assert not (tmp_path / "stale.json").exists()


@pytest.mark.parametrize("status,body,error,match", [
    (403, {}, KubernetesError, "HTTP 403"),
    (409, {}, AttemptConflict, "resource version or name conflict"),
    (200, [], ClusterUnavailable, "non-object response"),
])
def test_wait_propagates_gc_api_rejections(rig, sealed_attempt, monkeypatch, status, body, error, match):
    handle, pod, _ = sealed_attempt
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 0}}}]}
    original = rig.kube.transport.handle_request

    def reject(request):
        if request.method == "DELETE" and "/secrets/" in request.url.path:
            return httpx.Response(status, json=body)
        return original(request)

    monkeypatch.setattr(rig.kube.transport, "handle_request", reject)
    with pytest.raises(error, match=match):
        handle.wait(timeout=0)
    assert handle.attempt["cleanup_complete"] and not handle.attempt["objects_cleaned"]


def test_invalid_http_protocol_never_defers_object_cleanup(rig, sealed_attempt, monkeypatch):
    handle, pod, _ = sealed_attempt
    pod["status"] = {"phase": "Succeeded", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 0}}}]}
    original = rig.kube.transport.handle_request

    def invalid_reply(request):
        if request.method == "DELETE" and "/secrets/" in request.url.path:
            raise httpx.RemoteProtocolError("illegal status line", request=request)
        return original(request)

    monkeypatch.setattr(rig.kube.transport, "handle_request", invalid_reply)
    with pytest.raises(ClusterUnavailable):
        handle.wait(timeout=0)
    assert handle.attempt["cleanup_complete"] and not handle.attempt["objects_cleaned"]


def _before_controller_restart(directory, config):
    store = AttemptStore(directory)
    kube = FakeKubernetes()
    with httpx.Client(transport=kube.transport) as client:
        executor = ClusterExecutor(store, KubernetesClient("https://kube.example", "tests", client=client), config)
        first = SimpleNamespace(store=store, kube=kube, executor=executor, profile=config.profiles["cpu-test"])
        try:
            running, auth, _ = start(first, submit(first))
            return os.getpid(), running, auth, kube.objects
        finally:
            store.close()


def test_controller_process_restart_resumes_the_same_worker(rig, tmp_path):
    # The API server is simulated. The first ledger owner runs and exits in a
    # separate OS process, while its accepted Job and in-flight Pod survive.
    directory = tmp_path / "restart-ledger"
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as process:
        old_pid, running, auth, objects = process.submit(_before_controller_restart, directory, rig.config).result(15)
    assert old_pid != os.getpid()
    store = AttemptStore(directory)
    rig.kube.objects = objects
    executor = ClusterExecutor(store, rig.client, rig.config)
    try:
        restored = executor.submit("tests", "run-1", handler="cpu.probe", payload={}, profile_id=rig.profile.id)
        for key in ("attempt_id", "fencing_token", "job_uid", "pod_uid"):
            assert restored[key] == running[key]
        assert not executor.heartbeat(running["attempt_id"], **auth)["cancelled"]
        executor.publish(running["attempt_id"], result={"status": "succeeded", "cleanup_complete": True}, **auth)
        assert not executor.reconcile(running["attempt_id"])["cleanup_complete"]
        job = rig.kube.objects["jobs"][running["job_name"]]
        job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
        [pod] = rig.kube.objects["pods"].values()
        pod["status"] = {"phase": "Succeeded", "containerStatuses": [
            {"name": "worker", "state": {"terminated": {"exitCode": 0}}}]}
        terminal = executor.reconcile(running["attempt_id"])
        assert terminal["state"] == "succeeded" and terminal["objects_cleaned"]
        assert len(store.list()) == 1
        assert not any(call.method == "POST" for call in rig.kube.calls)
    finally:
        store.close()


def test_runner_timeout_cancels_the_job_it_stops_waiting_for(rig, tmp_path, monkeypatch):
    runner, _ = staging_runner(rig, tmp_path, monkeypatch)
    waits = []

    def pending(attempt_id, *, timeout=None, cancelled=None):
        waits.append(timeout)
        raise TimeoutError("Pod is still pending")
    monkeypatch.setattr(rig.executor, "wait", pending)
    with pytest.raises(TimeoutError, match="still pending"):
        runner.run("native_catalog", "slow", "cpu.probe", {}, profile=rig.profile, timeout=5)
    attempt = rig.store.list()[0]
    assert attempt["cancelled_at"] and not attempt["cleanup_complete"]
    assert rig.kube.objects["jobs"][attempt["job_name"]]["metadata"]["deletionTimestamp"]
    # The caller waits one termination grace for reclamation, then the reconciler owns it.
    assert waits == [5, rig.config.termination_seconds + 10]


def test_failed_submission_cleanup_never_replaces_the_submission_error(rig, tmp_path, monkeypatch, caplog):
    import sqlite3
    runner, inputs = staging_runner(rig, tmp_path, monkeypatch)

    def lost(_manifest):
        raise ClusterUnavailable("Unconfirmed Job submission")

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(rig.client, "create_job", lost)
    monkeypatch.setattr(rig.store, "references_input_bundle", locked)
    with pytest.raises(ClusterUnavailable, match="Unconfirmed"):
        runner.begin("dataset_inspection", "lost", "cpu.probe", {}, inputs={"data": b"data"}, profile=rig.profile)
    # Without proof that no receipt references it, the staged copy stays.
    [bundle] = (inputs / "bundles").iterdir()
    assert (bundle / "files/data").read_bytes() == b"data"
    assert "Staged input cleanup failed" in caplog.text


def test_lost_native_job_ack_fences_stream_retry_until_reclaimed(rig, tmp_path, monkeypatch):
    from fastapi import HTTPException
    from tests.native_execution.test_simpler_native_service import service_fixture

    fixture = service_fixture(tmp_path, monkeypatch, tmp_path / "native")
    manager, service, plan, *_ = next(fixture)
    try:
        value = service.create({"plan_id": plan["id"]})
        execution, stream = value["id"], value["streams"][0]["stream_id"]
        old = service.enqueue(execution, stream, {})["streams"][0]["run_id"]
        create_job, get_job = rig.client.create_job, rig.client.get_job
        accepted = []

        def lost(manifest):
            accepted.append(create_job(manifest))
            raise ClusterUnavailable("Job acknowledgement lost")

        def unavailable_readback(name):
            if accepted:
                raise ClusterUnavailable("Job readback unavailable")
            return get_job(name)

        monkeypatch.setattr(rig.client, "create_job", lost)
        monkeypatch.setattr(rig.client, "get_job", unavailable_readback)
        with pytest.raises(ClusterUnavailable):
            rig.executor.submit("native", old, handler="cpu.probe", payload={}, profile_id=rig.profile.id)
        monkeypatch.setattr(rig.client, "get_job", get_job)
        manager.store.update(old, status="failed")
        monkeypatch.setattr(manager, "cluster_execution", rig)
        monkeypatch.setattr(service.service, "_verify", lambda value: value["preflight"])
        assert service.get(execution)["streams"][0]["status"] == "cleaning_up"
        with pytest.raises(HTTPException, match="清理"):
            service.enqueue(execution, stream, {}, resume=True)
        assert service.retry_failed(execution, {})["streams"][0]["run_id"] == old
        with pytest.raises(HTTPException, match="清理"):
            service.lifecycle.delete(service.kind, execution)
        attempt = rig.store.list()[0]
        assert len(rig.kube.objects["jobs"]) == 1 and not attempt["cleanup_complete"]
        # An installation upgrading from the old retry behavior can already have a newer failed child.
        raw = service.service
        frozen = raw._load(execution)
        historical = raw._queue_streams(frozen, frozen["streams"], raw.Budget().model_dump())["streams"][0]["run_id"]
        manager.store.update(historical, status="failed")
        assert service.get(execution)["streams"][0]["status"] == "cleaning_up"
        assert service.list()["items"][0]["active_streams"] == 1
        with pytest.raises(HTTPException, match="清理"):
            service.enqueue(execution, stream, {}, resume=True)
        job = rig.kube.objects["jobs"][attempt["job_name"]]
        pod = rig.kube.pod(job)
        rig.executor.reconcile(attempt["attempt_id"])
        rig.executor.cancel(attempt["attempt_id"])
        assert not rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]
        job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
        pod["status"] = {"phase": "Failed", "containerStatuses": [{"state": {"terminated": {"exitCode": 1}}}]}
        rig.kube.save("pods", pod)
        assert rig.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]
        assert service.enqueue(execution, stream, {}, resume=True)["streams"][0]["run_id"] not in {old, historical}
    finally:
        try:
            next(fixture)
        except StopIteration:
            pass


def test_large_input_manifest_is_bound_on_pvc_and_failed_submission_cleanup_is_precise(rig, tmp_path, monkeypatch):
    from dataclasses import replace
    from local_platform.cluster_execution.artifacts import bundle_inputs
    from local_platform.cluster_execution.runner import RemoteWorkerRunner

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    config = replace(rig.config, controller_input_root=str(inputs), controller_output_root=str(tmp_path / "out"))
    monkeypatch.setattr(rig.executor, "configuration", config)
    runner = RemoteWorkerRunner(rig)
    files = {f"episodes/{i:05d}/observations.npz": b"x" for i in range(4500)}
    handle = runner.begin("dataset_inspection", "large", "cpu.probe", {}, inputs=files, profile=rig.profile)
    payload = handle.attempt["envelope"]["payload"]
    assert len(json.dumps(payload)) < 1024
    manifest, data = bundle_inputs(payload, handle.input_directory)
    assert len(manifest["files"]) == len(files) and (data / next(iter(files))).read_bytes() == b"x"
    path = handle.input_directory / payload["inputs"]["path"]
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"observations", b"observationX", 1))
    with pytest.raises(ValueError, match="digest"):
        bundle_inputs(payload, handle.input_directory)
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="byte budget"):
        runner.begin("dataset_inspection", "too-large", "cpu.probe", {"data": "x" * 524288}, profile=rig.profile)
    assert list((inputs / "bundles").iterdir()) == [handle.input_directory]
    with rig.store.transaction():
        rig.store.db.execute("UPDATE remote_attempts SET cleanup_complete=1 WHERE attempt_id=?", (handle.attempt_id,))
    assert handle.cleanup_inputs() and not handle.input_directory.exists()

    def lost(_manifest):
        raise ClusterUnavailable("Unconfirmed Job submission")
    monkeypatch.setattr(rig.client, "create_job", lost)
    with pytest.raises(ClusterUnavailable):
        runner.begin("dataset_inspection", "lost", "cpu.probe", {}, inputs={"data": b"data"}, profile=rig.profile)
    receipt = rig.store.list()[-1]
    assert (inputs / receipt["envelope"]["payload"]["input_subdirectory"] / "files/data").read_bytes() == b"data"


def test_published_model_claim_only_mounts_the_bound_model(rig, monkeypatch):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.cluster_execution.executor import _mount_published_input

    binding = {"ref": "artifact://default/7919afa8-7045-4d4c-b22a-5a14b4d23bed@1", "sha256": "a" * 64}
    profile = replace(rig.profile, model_artifact=binding)
    cfg = replace(rig.config, artifact_backend="s3", volumes=(), profiles={profile.id: profile},
                  callback_url="https://api/internal/v1")
    with pytest.raises(ValueError, match="object-pinned model"):
        replace(cfg, model_input_claims={"unknown": "published"})
    rig.executor.configuration = replace(cfg, model_input_claims={profile.id: "published"})
    monkeypatch.setattr(rig.store, "manifest", lambda _: None)
    payload = {"schema": OBJECT_SCHEMA, "model_inputs": dict(binding)}
    attempt = {"attempt_id": "model-claim-test", "job_name": "sim-model", "request_sha256": "b" * 64,
               "envelope": {"profile_id": profile.id, "profile_sha256": profile.sha256, "image_digest": profile.image,
                            "callback_url": cfg.callback_url, "requirements": profile.resources.to_dict(), "payload": payload}}
    pod = rig.executor._manifest(attempt)["spec"]["template"]["spec"]
    volume = next(v for v in pod["volumes"] if v["name"] == "published-model")
    assert volume["persistentVolumeClaim"] == {"claimName": "published", "readOnly": True}
    for c in (*pod["containers"], *pod["initContainers"]):
        mount = next(m for m in c["volumeMounts"] if m["name"] == "published-model")
        assert mount == {"name": "published-model", "mountPath": cfg.input_root + "/model",
                         "subPath": binding["sha256"], "readOnly": True}
    payload["model_inputs"]["sha256"] = "e" * 64
    with pytest.raises(ValueError, match="frozen profile"):
        rig.executor._manifest(attempt)
    # Some paired policies consume a nested model directory through a separate mount.
    nested = {"name": "execution-inputs", "mountPath": "/policy", "subPath": "model/checkpoints", "readOnly": True}
    peer = {"volumeMounts": [nested]}
    _mount_published_input({"volumes": [], "initContainers": [{"env": [], "volumeMounts": []}], "containers": [peer]},
                           "published", "model", binding["sha256"], cfg.input_root)
    assert nested["name"] == "published-model" and nested["subPath"] == binding["sha256"] + "/checkpoints"


def test_only_site_configuration_can_supply_object_trust(rig, tmp_path, monkeypatch):
    from unittest.mock import Mock

    client, store = Mock(namespace=rig.config.namespace), Mock()
    monkeypatch.setattr(AttemptStore, "from_environment", lambda *a, **kw: store)
    monkeypatch.setattr(KubernetesClient, "from_configuration", lambda config: client)
    name = "SIM_PLATFORM_WORKER_OBJECT_CA_CONFIG_MAP"
    monkeypatch.setenv(name, "../wrong")
    with pytest.raises(ValueError, match="object CA ConfigMap"):
        ClusterExecutor.from_configuration(tmp_path, rig.config)
    client.close.assert_called_once()
    store.close.assert_called_once()
    monkeypatch.setenv(name, "private-ca-v1")
    assert ClusterExecutor.from_configuration(tmp_path, rig.config).object_ca_config_map == "private-ca-v1"
    monkeypatch.delenv(name)
    assert ClusterExecutor.from_configuration(tmp_path, rig.config).object_ca_config_map is None


def test_object_input_volume_class_and_capacity_are_frozen(rig, monkeypatch):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA

    profile = rig.profile
    cfg = replace(rig.config, volumes=(), artifact_backend="s3", callback_url="https://api/internal/v1")
    with pytest.raises(ValueError, match="registered object-backed profile"):
        replace(cfg, input_storage_classes={"unknown": "scratch"})
    with pytest.raises(ValueError, match="input storage class"):
        replace(cfg, input_storage_classes={profile.id: "./bad"})
    with pytest.raises(ValueError, match="registered object-backed profile"):
        replace(cfg, input_staging_mib_per_second={"unknown": 24})
    staging_image = "example.invalid/transfer@sha256:" + "c" * 64
    with pytest.raises(ValueError, match="registered object-backed profile"):
        replace(cfg, input_staging_images={"unknown": staging_image})
    with pytest.raises(ValueError, match="registered object-backed profile"):
        replace(rig.config, input_staging_images={profile.id: staging_image})
    with pytest.raises(ValueError, match="pinned"):
        replace(cfg, input_staging_images={profile.id: "example.invalid/transfer:latest"})
    for value in (0, -1, True, "24"):
        with pytest.raises(ValueError, match="positive whole number"):
            replace(cfg, input_staging_mib_per_second={profile.id: value})
    attempt = {
        "attempt_id": "input-volume-test", "job_name": "sim-input", "request_sha256": "a" * 64,
        "envelope": {"profile_id": profile.id, "profile_sha256": profile.sha256,
                     "image_digest": profile.image, "callback_url": cfg.callback_url,
                     "requirements": profile.resources.to_dict(), "payload": {"schema": OBJECT_SCHEMA}},
    }
    monkeypatch.setattr(rig.store, "manifest", lambda _: None)
    rig.executor.configuration = cfg
    original = rig.executor._manifest(attempt)["spec"]["template"]["spec"]
    assert not any(v["name"] == "object-ca" for v in original["volumes"])
    assert not any(entry["name"] == "SSL_CERT_FILE"
                   for c in original["containers"] + original["initContainers"] for entry in c["env"])
    assert original["volumes"][0] == {"name": "execution-inputs", "emptyDir": {"sizeLimit": "1024Mi"}}
    assert original["initContainers"][0]["image"] == profile.image
    assert original["initContainers"][0]["command"][0] == profile.command[0]
    rate_name = "SIM_PLATFORM_STAGE_MIB_PER_SECOND"
    assert rate_name not in {v["name"] for v in original["initContainers"][0]["env"]}
    rig.executor.configuration = replace(cfg, input_storage_classes={profile.id: "scratch.example"},
                                         input_staging_mib_per_second={profile.id: 24},
                                         input_staging_images={profile.id: staging_image})
    frozen = rig.executor._manifest(attempt)
    monkeypatch.setattr(rig.store, "manifest", lambda _: frozen)
    pod = deepcopy(frozen["spec"]["template"])
    assert pod["spec"]["initContainers"][0]["image"] == staging_image
    assert pod["spec"]["initContainers"][0]["command"][0] == "python"
    assert pod["spec"]["containers"][0]["image"] == profile.image
    assert {v["name"]: v.get("value") for v in pod["spec"]["initContainers"][0]["env"]}[rate_name] == "24"
    assert all(rate_name not in {v["name"] for v in c["env"]} for c in pod["spec"]["containers"])
    template = pod["spec"]["volumes"][0]["ephemeral"]["volumeClaimTemplate"]
    assert template["metadata"]["labels"] == rig.executor._labels(attempt)
    rig.kube.save("storageclasses", {"metadata": {"name": "scratch.example"}, "reclaimPolicy": "Delete"})
    assert rig.executor.client.storage_class("scratch.example")["reclaimPolicy"] == "Delete"
    label = template["metadata"]["labels"]
    rig.kube.save("persistentvolumeclaims", {"metadata": {"name": "worker-execution-inputs", "labels": label}})
    records = [{"name": "worker"}]
    assert not rig.executor._input_storage_reclaimed(attempt, frozen, [], records)
    rig.kube.objects["persistentvolumeclaims"].clear()
    pv = {"metadata": {"name": "volume"}, "spec": {"claimRef": {"namespace": cfg.namespace, "name": "worker-execution-inputs"}}}
    rig.kube.save("persistentvolumes", pv)
    assert not rig.executor._input_storage_reclaimed(attempt, frozen, [], records)
    rig.kube.objects["persistentvolumes"].clear()
    assert rig.executor._input_storage_reclaimed(attempt, frozen, [], records)
    claim = template["spec"]
    assert claim == {"storageClassName": "scratch.example", "accessModes": ["ReadWriteOnce"],
                     "resources": {"requests": {"storage": "1127Mi"}}}
    assert pod["spec"]["volumes"][1] == original["volumes"][1]
    assert next(m for m in pod["spec"]["containers"][0]["volumeMounts"] if m["name"] == "execution-inputs")["readOnly"]
    rig.executor.configuration = cfg
    claim["resources"]["requests"]["storage"] = str(1127 * 1024**2)
    rig.executor._validate_pod_spec(attempt, pod)
    pod["spec"]["initContainers"][0]["image"] = profile.image
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, pod)
    pod["spec"]["initContainers"][0]["image"] = staging_image
    claim["resources"]["requests"]["storage"] = "2Gi"
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, pod)
    claim["resources"]["requests"]["storage"] = str(1127 * 1024**2)
    claim["storageClassName"] = "wrong"
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, pod)


def environment_source(rig):
    gpu = GPUClass("render", "fixture", 8192, {"nvidia.com/gpu.product": "fixture",
                   "execution.sim-platform.io/gpu-sharing": "exclusive"})
    ref = "artifact://default/7919afa8-7045-4d4c-b22a-5a14b4d23bed@"
    binding = {"ref": ref + "3", "sha256": "c" * 64, "file_count": 3,
               "expanded_bytes": 128 * 1024**2, "layout": "libero-native/libero-vla-default.v1"}
    profile = replace(rig.profile, id="libero", resources=Resources(1, 512, 4096, 1024),
                      gpu_class=gpu, source_artifact=binding,
                      handlers=("runtime.probe", "service.evaluation_preflight", "service.evaluation"))
    config = replace(rig.config, artifact_backend="s3", volumes=(), profiles={profile.id: profile},
                     callback_url="https://api/internal/v1", routes={"generic_run.libero": profile.id},
                     evaluation_input_replicas={profile.id: {"claim": "assets", "source": "d" * 64}})
    return config, profile, ref


@pytest.mark.parametrize("handler", ["runtime.probe", "service.evaluation_preflight", "service.evaluation"])
def test_environment_job_reuses_the_same_sealed_source_at_registered_mounts(rig, handler):
    from local_platform.cluster_execution.artifacts import MANIFEST_FILE, OBJECT_SCHEMA, digest

    config, profile, ref = environment_source(rig)
    descriptor = {"path": MANIFEST_FILE, "size_bytes": 329, "sha256": "f" * 64}
    revisions = {
        ref + "1": {"sha256": "b" * 64, "files": [descriptor]},
        ref + "3": {"sha256": "c" * 64, "files": [
            {"path": "runtime-data.zip", "size_bytes": 64 * 1024**2, "sha256": "8" * 64}]},
    }
    rig.executor.artifacts = SimpleNamespace(resolve=lambda project, name: revisions[name])
    rig.executor.configuration = config
    payload = {"schema": OBJECT_SCHEMA, "artifact_ref": ref + "1", "artifact_manifest_sha256": "b" * 64,
               "invocation": {}, "input_subdirectory": "bundle", "input_manifest_sha256": digest([]),
               "inputs": descriptor}
    request = rig.executor.frozen_request(handler=handler, profile_id=profile.id, payload=payload)
    assert request["payload"]["source_inputs"]["ref"] == ref + "3"
    attempt = rig.store.create(scope="tests", run_id="env", namespace=config.namespace, request=request)
    job = rig.executor._manifest(attempt)
    pod = job["spec"]["template"]["spec"]
    assert job["metadata"]["annotations"]["execution.sim-platform.io/volume-inputs"] == attempt["request_sha256"]
    assert [v["persistentVolumeClaim"] for v in pod["volumes"] if v["name"] == "published-source"] == [
        {"claimName": "assets", "readOnly": True}]
    source = "c" * 64 + "/source"
    for container in (*pod["initContainers"], *pod["containers"]):
        env = {v["name"]: v.get("value") for v in container["env"]}
        assert json.loads(env["SIM_PLATFORM_EVALUATION_INPUT_SEALS"]) == {"source": "d" * 64}
        mounts = [m for m in container["volumeMounts"] if m["name"] == "published-source"]
        assert mounts and all(m["readOnly"] for m in mounts)
        paths = {m["mountPath"]: m["subPath"] for m in mounts}
        assert paths[config.input_root + "/source"] == source
        if container in pod["containers"]:
            for name in ("assets", "bddl_files", "init_files"):
                root = config.runtime_root + "/.runtimes/sources/libero-source/libero/libero/"
                assert paths[root + name] == source + "/" + name


def test_environment_replicas_require_a_scoped_standalone_source_only_profile(rig):
    config, profile, ref = environment_source(rig)
    for routes in ({}, {"generic_run": profile.id}, {"generic_run.unknown": profile.id},
                   {"generic_run.robotwin": profile.id}, {"generic_run.libero": "missing"}):
        with pytest.raises(ValueError):
            replace(config, routes=routes)
    for changes in ({"handlers": (*profile.handlers, "service.native")},
                    {"handlers": profile.handlers[:-1]}, {"source_artifact": None},
                    {"resources": Resources(1, 512, 0, 1024), "gpu_class": None}):
        with pytest.raises(ValueError):
            replace(config, profiles={profile.id: replace(profile, **changes)})
    model = {"ref": ref + "2", "sha256": "a" * 64}
    with pytest.raises(ValueError, match="profile"):
        replace(config, profiles={profile.id: replace(profile, model_artifact=model)},
                model_input_claims={profile.id: "model"},
                evaluation_input_replicas={profile.id: {"claim": "assets", "source": "d" * 64,
                                                         "model": "e" * 64}})


def _input_job(rig, mode, areas, model_bytes=640 * 1024**2):
    from local_platform.cluster_execution.artifact_store.bundles import validate_bundle
    from local_platform.cluster_execution.artifact_store.storage import MIB
    from local_platform.cluster_execution.artifacts import MANIFEST_FILE, OBJECT_SCHEMA, digest

    ref = "artifact://default/7919afa8-7045-4d4c-b22a-5a14b4d23bed@"
    model = {"ref": ref + "2", "sha256": "a" * 64} if "model" in areas else None
    source = ({"ref": ref + "3", "sha256": "c" * 64, "file_count": 3, "expanded_bytes": 128 * MIB,
               "layout": "robocasa-mimicgen/OpenFridgeDrawer"} if "source" in areas else None)
    descriptor = {"path": MANIFEST_FILE, "size_bytes": 329, "sha256": "f" * 64}
    revisions = {
        ref + "1": {"sha256": "b" * 64, "files": [descriptor]},
        ref + "2": {"sha256": "a" * 64, "files": [
            {"path": "params", "size_bytes": model_bytes, "sha256": "e" * 64}]},
        ref + "3": {"sha256": "c" * 64, "files": [
            {"path": "runtime-data.zip", "size_bytes": 64 * MIB, "sha256": "8" * 64}]},
    }
    prepared = mode in {"freeze", "generation", "wrong-cache"}
    handler = "generation.freeze" if mode == "freeze" else "cli.generation" if prepared else "service.native"
    profile = replace(rig.profile, model_artifact=model, source_artifact=source, handlers=(handler,))
    replica = mode not in {"model-claim", "staged"} and not prepared
    seals = {area: "d" * 64 for area in areas}
    if source:
        seals["claim"] = "inputs"
    cfg = replace(rig.config, artifact_backend="s3", volumes=(), profiles={profile.id: profile},
                  callback_url="https://api/internal/v1",
                  model_input_claims={profile.id: "published"} if model and (replica or mode == "model-claim") else {},
                  evaluation_input_replicas={profile.id: seals} if replica else {})
    rig.executor.configuration = cfg
    payload = validate_bundle(SimpleNamespace(resolve=lambda project, name: revisions[name]),
        {"schema": OBJECT_SCHEMA, "artifact_ref": ref + "1", "artifact_manifest_sha256": "b" * 64,
         "invocation": {}, "input_subdirectory": "bundle", "input_manifest_sha256": digest([]), "inputs": descriptor},
        profile.resources.ephemeral_storage_mib, model, source, fixed_on_volume=prepared or replica)
    if prepared:
        payload["prepared_generation"] = {"key": "d" * 64, "claim": "gen"}
    request = {"profile_id": profile.id, "profile_sha256": profile.sha256, "image_digest": profile.image,
               "handler": handler, "payload": payload, "callback_url": cfg.callback_url,
               "deadline_seconds": profile.wall_seconds, "requirements": profile.resources.to_dict()}
    attempt = rig.store.create(scope="tests", run_id="upload-budget", namespace=cfg.namespace, request=request)
    key = attempt["attempt_id"]
    manifest = rig.executor._manifest(attempt)
    annotation = "execution.sim-platform.io/volume-inputs"
    meta = manifest["metadata"]
    assert (annotation in meta["annotations"]) == (prepared or replica)
    volumes = manifest["spec"]["template"]["spec"]["volumes"]
    if mode == "legacy":
        meta["annotations"].pop(annotation)
    elif mode == "wrong-attempt":
        meta["labels"]["execution.sim-platform.io/attempt"] = "other"
    elif mode == "wrong-request":
        meta["annotations"][annotation] = "0" * 64
    elif mode == "partial":
        volumes.remove(next(v for v in volumes if v["name"] == "published-source"))
    elif mode == "wrong-cache":
        cache = next(v for v in volumes if v["name"] == "generation-cache")
        cache["persistentVolumeClaim"]["claimName"] = "other"
    rig.store.freeze_manifest(key, manifest)
    return rig.store.get(key), revisions[ref + "1"], annotation


@pytest.mark.parametrize("areas", [("model",), ("source",), ("model", "source")])
@pytest.mark.parametrize("mode", ["replica", "freeze", "generation", "staged", "legacy", "wrong-attempt",
                                  "wrong-request", "wrong-cache"])
def test_fixed_input_capacity_comes_only_from_the_frozen_job(rig, mode, areas, monkeypatch):
    _check_fixed_upload_limit(rig, mode, areas, monkeypatch)


@pytest.mark.parametrize("mode", ["model-claim", "partial"])
def test_partial_mount_does_not_exempt_unsealed_inputs(rig, mode, monkeypatch):
    _check_fixed_upload_limit(rig, mode, ("model", "source"), monkeypatch)


def test_replica_larger_than_scratch_can_return_a_small_result(rig, monkeypatch):
    model_bytes = 12 * 1024**3
    with pytest.raises(ValueError, match="Frozen model"):
        _input_job(rig, "staged", ("model",), model_bytes)
    _check_fixed_upload_limit(rig, "replica", ("model",), monkeypatch, model_bytes)


def _check_fixed_upload_limit(rig, mode, areas, monkeypatch, model_bytes=640 * 1024**2):
    from contextlib import nullcontext
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.cluster_execution.artifact_store.storage import MIB

    attempt, frozen, annotation = _input_job(rig, mode, areas, model_bytes)
    key = attempt["attempt_id"]

    class Accepted(Exception):
        pass

    class NoDatabase:
        def execute(self, sql, params):
            assert sql.startswith("SELECT pg_advisory_xact_lock(")
            raise Accepted()

    store = object.__new__(ArtifactStore)
    store.db, store.ledger, store.max_bytes = NoDatabase(), rig.store, 16 * 1024**3
    store.resolve = lambda project, ref: frozen
    store._authorize = lambda *args, **kw: ({"project_id": "default", "id": "task"}, attempt)
    monkeypatch.setattr(rig.store, "unit_of_work", lambda **kw: nullcontext(), raising=False)
    worker = {"attempt_id": key, "pod_uid": "pod"}
    calls = []
    original = rig.store.manifest

    def read(attempt_id):
        calls.append(attempt_id)
        return original(attempt_id)

    monkeypatch.setattr(rig.store, "manifest", read)

    def upload(size):
        store.open_upload("default", "worker", "frame", [{"path": "result", "sha256": "8" * 64, "size_bytes": size}],
                          provenance_kind="ATTEMPT", worker=worker, metadata={annotation: attempt["request_sha256"]})

    available = rig.profile.resources.ephemeral_storage_mib * MIB - 329
    charged = (model_bytes if "model" in areas else 0) + (192 * MIB if "source" in areas else 0)
    if available > charged:
        with pytest.raises(Accepted):
            upload(available - charged)
    with pytest.raises(ValueError, match="frozen byte budget"):
        upload(available + 1)
    assert not calls
    expected = Accepted if mode in {"replica", "freeze", "generation"} else ValueError
    for output in (max(1, available - charged + 1), available):
        with pytest.raises(expected):
            upload(output)
    assert calls == [key, key]

    with rig.store.transaction():
        rig.store.database.execute("UPDATE remote_attempts SET job_manifest_sha256=? WHERE attempt_id=?", ("f" * 64, key))
    with pytest.raises(AttemptFenced, match="manifest digest"):
        upload(available)
