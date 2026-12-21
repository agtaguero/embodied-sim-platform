"""Cancellation across the two one-GPU ManiSkill profiles, with a simulated Kubernetes API."""

from contextlib import ExitStack, closing
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterExecutor, ClusterProfile
from local_platform.cluster_execution.artifacts import MANIFEST_FILE, OBJECT_SCHEMA, digest
from local_platform.cluster_execution.models import POD_FINALIZER, AttemptConflict, AttemptFenced
from local_platform.cluster_execution.protocol import AttemptProtocol
from tests.cluster_execution import test_executor as cluster
from tests.cluster_execution.test_gpu_grants import evidence
from tests.cluster_execution.test_profile_v2 import maniskill_profile_document
from tests.control_plane import test_postgres_split as split

api_db = split.api_db
rig = cluster.rig


@pytest.fixture
def pairs(rig, monkeypatch):
    profiles = {}
    for adapter, checkpoint in (
        ("maniskill-ppo", "maniskill-ppo.LiftPegUpright-v1.pd_joint_delta_pos"),
        ("maniskill-rgb-sac", "rgb-sac"),
    ):
        doc = maniskill_profile_document(rig, adapter, checkpoint)
        doc.update(id=adapter, placement={"priorityClassName": "sim-batch"})
        profiles[adapter] = ClusterProfile.from_dict(doc)
    rig.config = replace(
        rig.config, profiles=profiles, volumes=(), artifact_backend="s3", callback_url="https://api/internal/v1"
    )
    rig.kube.objects["priorityclasses"] = {"sim-batch": {"preemptionPolicy": "Never"}}
    sim = profiles["maniskill-ppo"]
    rig.kube.save(
        "nodes",
        {
            "metadata": {
                "name": "worker-node",
                "labels": {
                    **sim.gpu_class.node_selector,
                    "nvidia.com/gpu.memory": "24564",
                    "nvidia.com/gpu.count": "1",
                },
            },
            "status": {
                "capacity": {"nvidia.com/gpu": "1"},
                "allocatable": {"nvidia.com/gpu": "1"},
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        },
    )
    rig.bootstrap = evidence(image=sim.image, cpu=4, ram=12288)
    rig.bootstrap["policy"] = evidence(None, image=sim.policy["topology"]["policy_image"], cpu=1, ram=2048)

    # Stub object resolution only. Exercise bundle validation and freeze the actual paired Job.
    ref = "artifact://default/00000000-0000-4000-8000-000000000002@1"
    descriptor = {"path": MANIFEST_FILE, "size_bytes": 128, "sha256": "e" * 64}
    revisions = {
        ref: {"sha256": "a" * 64, "files": [descriptor]},
        sim.model_artifact["ref"]: {
            "sha256": sim.model_artifact["sha256"],
            "files": [{"path": "checkpoints/fixture", "size_bytes": 16, "sha256": "d" * 64}],
        },
    }
    objects = SimpleNamespace(resolve=lambda project, name: revisions[name])
    monkeypatch.setattr("local_platform.cluster_execution.artifact_store.api.configured_artifacts", lambda _: objects)
    rig.payload = {
        "schema": OBJECT_SCHEMA,
        "artifact_ref": ref,
        "artifact_manifest_sha256": revisions[ref]["sha256"],
        "input_subdirectory": "bundle",
        "input_manifest_sha256": digest([]),
        "inputs": descriptor,
        "invocation": {"source": "maniskill_native"},
    }
    return rig


def assigned(rig, executor, attempt):
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    pod = rig.kube.pod(job, name=attempt["job_name"] + "-pod")
    assert {c["name"] for c in pod["spec"]["containers"]} == {"worker", "policy"}
    pod["status"]["containerStatuses"].append({"name": "policy", "state": {"running": {}}})
    executor.reconcile(attempt["attempt_id"])
    auth = {
        "fencing_token": attempt["fencing_token"],
        "pod_uid": pod["metadata"]["uid"],
        "token": executor.store.worker_token(attempt["attempt_id"]),
    }
    return job, pod, auth


def cancel_with_policy_running(rig, executor):
    first = executor.submit("native", "lift", handler="service.native", profile_id="maniskill-ppo", payload=rig.payload)
    key = first["attempt_id"]
    job, pod, auth = assigned(rig, executor, first)
    assert executor.start_worker(key, evidence=rig.bootstrap, **auth)["accepted"]
    assert executor.cancel(key)["state"] == "cancelling"
    assert executor.heartbeat(key, **auth)["cancelled"]
    pod["metadata"]["deletionTimestamp"] = job["metadata"]["deletionTimestamp"]
    pod["status"]["containerStatuses"][0]["state"] = {"terminated": {"exitCode": 143}}
    assert not executor.reconcile(key)["cleanup_complete"]
    assert POD_FINALIZER in pod["metadata"]["finalizers"]
    return key, job, pod, auth


def assert_no_publication(rig, executor, key, auth):
    result = {"status": "succeeded", "bootstrap": rig.bootstrap, "cleanup_complete": True}
    with pytest.raises(AttemptFenced, match="cannot publish"):
        executor.publish(key, result=result, **auth)
    assert executor.store.get(key)["result_sha256"] is None


@pytest.mark.parametrize("field, extra", [("args", ["--extra"]), ("envFrom", [{"configMapRef": {"name": "extra"}}])])
def test_changed_peer_launch_expires_split_callback_eligibility(pairs, monkeypatch, field, extra):
    monkeypatch.setattr(pairs.store, "invalidate_absent_pods", Mock(), raising=False)
    executor = ClusterExecutor(pairs.store, pairs.client, pairs.config)
    attempt = executor.submit("native", "lift", handler="service.native", profile_id="maniskill-ppo", payload=pairs.payload)
    key = attempt["attempt_id"]
    _, pod, auth = assigned(pairs, executor, attempt)
    seen = Mock(wraps=pairs.store.observe_pod)
    monkeypatch.setattr(pairs.store, "observe_pod", seen)
    peer = next(c for c in pod["spec"]["containers"] if c["name"] == "policy")
    peer[field] = extra
    with pytest.raises(AttemptFenced, match="frozen"):
        executor.reconcile(key)
    assert not seen.call_args.kwargs.get("eligible", False)
    with pytest.raises(AttemptFenced, match="frozen"):
        executor.start_worker(key, evidence=pairs.bootstrap, **auth)
    assert pairs.store.get(key)["pod_uid"] is None


def test_postgres_peer_drift_revokes_observed_grant_until_verified_again(pairs, postgres_credentials, tmp_path):
    with closing(AttemptStore.from_environment(tmp_path)) as store:
        store.db.execute("UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'",
                         ([p.sha256 for p in pairs.config.profiles.values()],))
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        attempt = executor.submit("native", "lift", handler="service.native", profile_id="maniskill-ppo", payload=pairs.payload)
        key = attempt["attempt_id"]
        _, pod, auth = assigned(pairs, executor, attempt)
        callback = AttemptProtocol(store, pairs.config)
        peer = next(c for c in pod["spec"]["containers"] if c["name"] == "policy")
        peer["args"] = ["--extra"]
        with pytest.raises(AttemptFenced, match="frozen"):
            executor.reconcile(key)
        with pytest.raises(AttemptFenced, match="did not authorize"):
            callback.start_worker(key, evidence=pairs.bootstrap, **auth)
        del peer["args"]
        with pytest.raises(AttemptFenced, match="did not authorize"):
            callback.start_worker(key, evidence=pairs.bootstrap, **auth)
        executor.reconcile(key)
        assert callback.start_worker(key, evidence=pairs.bootstrap, **auth)["accepted"]


def _candidate(pairs, executor):
    attempt = executor.submit("native", "lift", handler="service.native", profile_id="maniskill-ppo", payload=pairs.payload)
    key = attempt["attempt_id"]
    job, pod, auth = assigned(pairs, executor, attempt)
    assert executor.start_worker(key, evidence=pairs.bootstrap, **auth)["accepted"]
    result = {"status": "succeeded", "bootstrap": pairs.bootstrap, "cleanup_complete": True}
    return key, job, pod, auth, result


def _exit(pod, worker, policy):
    pod["status"] = {
        "phase": "Failed" if worker or policy else "Succeeded",
        "containerStatuses": [
            {"name": name, "state": {"terminated": {"exitCode": status}}}
            for name, status in (("worker", worker), ("policy", policy))
        ],
    }


@pytest.mark.parametrize("worker, policy", [(0, 137), (1, 0), (0, 0)])
def test_paired_candidate_uses_only_own_exit_after_pod_gc(pairs, monkeypatch, tmp_path, worker, policy):
    def controller(store):
        monkeypatch.setattr(store, "invalidate_absent_pods", Mock(), raising=False)
        return ClusterExecutor(store, pairs.client, pairs.config)

    executor = controller(pairs.store)
    key, job, owner, auth, result = _candidate(pairs, executor)
    receipt = executor.publish(key, result=result, **auth)
    duplicate = pairs.kube.pod(job, name="other")
    assert duplicate["metadata"]["uid"] != auth["pod_uid"]
    _exit(duplicate, 1, 137)
    _exit(owner, worker, policy)
    # An incomplete observation cannot prove cleanup, even if the candidate exists.
    peer = owner["status"]["containerStatuses"].pop()
    assert not executor.reconcile(key)["cleanup_complete"]
    assert POD_FINALIZER in owner["metadata"]["finalizers"]
    owner["status"]["containerStatuses"].append(peer)
    assert not executor.reconcile(key)["cleanup_complete"]
    assert all(p["terminal"] for p in pairs.store.pods(key))
    pairs.store.close()
    pairs.kube.objects["pods"].clear()
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    with closing(AttemptStore(tmp_path)) as store:
        restored = controller(store).reconcile(key)
        assert restored["cleanup_complete"]
        assert restored["result_sha256"] == receipt["result_sha256"] and restored["result"] == result
        assert restored["state"] == ("failed" if worker or policy else "succeeded")
        if not (worker or policy):
            assert not restored["last_error"]


def test_recovery_uses_the_failed_owner_phase_saved_by_an_older_controller(pairs, monkeypatch):
    monkeypatch.setattr(pairs.store, "invalidate_absent_pods", Mock(), raising=False)
    executor = ClusterExecutor(pairs.store, pairs.client, pairs.config)
    key, job, _, auth, result = _candidate(pairs, executor)
    executor.publish(key, result=result, **auth)
    # Old ledgers retained the terminal phase but did not reject an earlier successful result.
    with pairs.store.transaction(attempt_id=key):
        pairs.store.database.execute(
            "UPDATE remote_pods SET terminal=1,phase='Failed' WHERE attempt_id=? AND uid=?",
            (key, auth["pod_uid"]),
        )
    pairs.kube.objects["pods"].clear()
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    recovered = executor.reconcile(key)
    assert recovered["cleanup_complete"] and recovered["state"] == "failed"


def test_owner_exit_failure_blocks_late_candidate(pairs, monkeypatch):
    monkeypatch.setattr(pairs.store, "invalidate_absent_pods", Mock(), raising=False)
    executor = ClusterExecutor(pairs.store, pairs.client, pairs.config)
    key, _, pod, auth, result = _candidate(pairs, executor)
    _exit(pod, 0, 137)
    assert not executor.reconcile(key)["cleanup_complete"]
    with pytest.raises(AttemptFenced):
        executor.publish(key, result=result, **auth)


def test_postgres_paired_candidate_cannot_publish_after_peer_failure(pairs, postgres_credentials, tmp_path, monkeypatch):
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore

    with closing(AttemptStore.from_environment(tmp_path)) as store:
        store.db.execute(
            "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'",
            ([p.sha256 for p in pairs.config.profiles.values()],),
        )
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        key, job, pod, auth, result = _candidate(pairs, executor)
        worker = dict(auth, attempt_id=key)
        objects = ArtifactStore(store, None)
        # Use a real sealed, empty output revision. Only the frozen input is a fixture.
        inputs = {"sha256": pairs.payload["artifact_manifest_sha256"], "files": [pairs.payload["inputs"]]}
        with monkeypatch.context() as frozen:
            frozen.setattr(objects, "resolve", lambda *_: inputs)
            upload = objects.open_upload("default", "worker", "finished", [], worker=worker, provenance_kind="ATTEMPT")
        sealed = objects.seal(upload["upload_id"], "default", "worker", worker=worker)
        manifest = {"size_bytes": 0, "files": []}
        revision = objects.resolve("default", sealed["ref"], candidate=key)
        result.update(artifact_ref=sealed["ref"], artifact_manifest_sha256=revision["sha256"],
                      artifacts={"sha256": digest(manifest)})
        accepted = executor.publish(key, result=result, **auth)
        task = accepted["candidate_receipt"]["task_id"]
        assert store.task_detail(task, project="default")["status"] == "FINALIZING"
        _exit(pod, 0, 137)
        assert not executor.reconcile(key)["cleanup_complete"]
        next_request = executor.frozen_request(handler="service.native", profile_id="maniskill-rgb-sac", payload=pairs.payload)
        queued = store.accept_task("native", "cube", "cube", next_request)
        assert store.prepare_queued(pairs.config.namespace) is None

    pairs.kube.objects["pods"].clear()
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    with closing(AttemptStore.from_environment(tmp_path)) as store:
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        stopped = executor.reconcile(key)
        with pytest.raises(AttemptFenced):
            store.commit_verified_output(key, manifest, digest(manifest))
        assert stopped["cleanup_complete"] and stopped["state"] == "failed"
        assert store.task_detail(task, project="default")["status"] == "FAILED"
        assert stopped["result_sha256"] == accepted["result_sha256"]
        assert store.db.execute("SELECT outcome FROM result_candidates WHERE attempt_id=%s", (key,)).fetchone()[0] == "succeeded"
        assert not store.db.execute("SELECT 1 FROM publications").fetchone()
        assert store.db.execute("SELECT state FROM artifact_uploads WHERE id=%s", (upload["upload_id"],)).fetchone()[0] == "SEALED"
        assert store.prepare_queued(pairs.config.namespace)["task_id"] == queued["id"]


@pytest.mark.parametrize("observed", [
    None,
    [{"name": "debug", "state": {"running": {}}}],
    [{"name": "debug", "state": {"waiting": {}}}],
    [{"name": "debug", "state": {"terminated": {"exitCode": 137, "reason": "ContainerStatusUnknown"}}}],
    [{"name": "debug", "state": {"terminated": {"exitCode": False}}}],
    [{"name": "debug", "state": {"terminated": None}}],
    [{"name": "debug", "state": None}],
    [{"name": "debug", "state": {"terminated": {"exitCode": 0}, "running": {}}}],
    [{"name": "other", "state": {"terminated": {"exitCode": 0}}}],
    [{"name": "debug", "state": {"terminated": {"exitCode": 0}}}] * 2,
], ids=["missing", "running", "waiting", "unknown", "bad-exit", "null-exit", "null-state", "conflict",
        "wrong-name", "duplicate"])
def test_cancelled_pair_needs_confirmed_debug_container_exit(pairs, monkeypatch, observed):
    monkeypatch.setattr(pairs.store, "invalidate_absent_pods", Mock(), raising=False)
    executor = ClusterExecutor(pairs.store, pairs.client, pairs.config)
    key, job, pod, _, _ = _candidate(pairs, executor)
    # A debugger can be attached after the worker passed admission.
    pod["spec"]["ephemeralContainers"] = [{"name": "debug"}]
    assert executor.cancel(key)["state"] == "cancelling"
    job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
    _exit(pod, 143, 0)
    if observed is not None:
        pod["status"]["ephemeralContainerStatuses"] = observed
    assert not executor.reconcile(key)["cleanup_complete"]
    assert POD_FINALIZER in pod["metadata"]["finalizers"]
    with pytest.raises(AttemptConflict, match="termination"):
        pairs.store.mark_reclaimed(key)
    pod["status"]["ephemeralContainerStatuses"] = [{"name": "debug", "state": {"terminated": {"exitCode": 143}}}]
    stopped = executor.reconcile(key)
    assert stopped["state"] == "cancelled" and stopped["cleanup_complete"]


def test_cpu_policy_exit_and_foreground_cleanup_fence_the_card_across_restart(pairs, monkeypatch, tmp_path):
    # SQLite checks placement synchronously. Capture split-callback invalidations here;
    # the PostgreSQL test below exercises the actual observation lease and queue.
    def controller(store):
        monkeypatch.setattr(store, "invalidate_absent_pods", Mock(), raising=False)
        return ClusterExecutor(store, pairs.client, pairs.config)

    executor = controller(pairs.store)
    key, job, pod, auth = cancel_with_policy_running(pairs, executor)
    pairs.store.invalidate_absent_pods.assert_called_with(key, [])
    pairs.store.close()
    with closing(AttemptStore(tmp_path)) as store:
        executor = controller(store)
        assert_no_publication(pairs, executor, key, auth)
        with pytest.raises(AttemptConflict, match="cleanup"):
            executor.submit(
                "native",
                "lift",
                handler="service.native",
                profile_id="maniskill-ppo",
                payload=pairs.payload,
                retry=True,
            )

        # Simulate a premature allocation by the plugin after the GPU side exited.
        other = executor.submit(
            "native", "cube", handler="service.native", profile_id="maniskill-rgb-sac", payload=pairs.payload
        )
        _, _, next_auth = assigned(pairs, executor, other)
        other_key = other["attempt_id"]

        def blocked():
            assert not executor.reconcile(key)["cleanup_complete"]
            with pytest.raises(AttemptFenced, match="GPU reservation"):
                executor.start_worker(other_key, evidence=pairs.bootstrap, **next_auth)
            assert store.get(other_key)["pod_uid"] is None

        blocked()
        pod["status"]["phase"] = "Failed"
        policy = pod["status"]["containerStatuses"].pop()
        blocked()
        assert not store.pods(key)[0]["terminal"]
        assert POD_FINALIZER in pod["metadata"]["finalizers"]
        policy["state"] = {"terminated": {"exitCode": 0}}
        pod["status"]["containerStatuses"].append(policy)
        blocked()
        assert store.pods(key)[0]["terminal"]
        assert POD_FINALIZER not in pairs.kube.objects["pods"][pod["metadata"]["name"]]["metadata"]["finalizers"]
        job["metadata"]["finalizers"].remove("foregroundDeletion")
        result = executor.reconcile(key)
        assert result["state"] == "cancelled" and result["cleanup_complete"]
        assert executor.start_worker(other_key, evidence=pairs.bootstrap, **next_auth)["accepted"]
        assert_no_publication(pairs, executor, key, auth)


def test_postgres_split_api_same_card_conflicts_until_both_processes_are_reclaimed(pairs, api_db, tmp_path):
    """Simulate a duplicate device assignment despite two valid slots. No actual GPU or Kubernetes API."""
    from local_platform.app.public_dispatch import PublicDispatch
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from tests.cluster_execution.test_postgres_tasks import concurrent

    def callback(stack):
        db = PostgresAttemptDatabase(api_db[0], None)
        return PublicDispatch(stack.enter_context(closing(PostgresAttemptStore(tmp_path, database=db))), pairs.config)

    def start(client, request):
        return client.start_worker(request.key, evidence=request.evidence, **request.auth)["accepted"]

    def race(client, request):
        try:
            return start(client, request)
        except AttemptFenced as exc:
            assert "GPU reservation" in str(exc)
            return False

    with ExitStack() as stack:
        store = stack.enter_context(closing(AttemptStore.from_environment(tmp_path)))
        store.db.execute("UPDATE execution_pools SET active_capacity=2,gpu_profile_digests=%s WHERE id='gpu'",
                         ([p.sha256 for p in pairs.config.profiles.values()],))
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        requests = []
        for profile_id in pairs.config.profiles:
            attempt = executor.submit("native", profile_id, handler="service.native", profile_id=profile_id,
                                      payload=pairs.payload)
            job, pod, auth = assigned(pairs, executor, attempt)
            requests.append(SimpleNamespace(key=attempt["attempt_id"], job=job, pod=pod, auth=auth,
                                            evidence=deepcopy(pairs.bootstrap)))
        left, right = requests
        device, = right.evidence["gpu_devices"]
        device["uuid"] = device["uuid"].upper()
        right.evidence["cuda_visible_uuids"] = [device["uuid"]]
        first, second = callback(stack), callback(stack)
        outcomes = concurrent([lambda: race(first, left), lambda: race(second, right)])
        assert sorted(outcomes) == [False, True]
        owner, other = requests[outcomes.index(True)], requests[outcomes.index(False)]
        assert store.db.execute("SELECT attempt_id,state FROM worker_leases").fetchall() == [
            {"attempt_id": owner.key, "state": "ACTIVE"}
        ]
        assert store.get(other.key)["pod_uid"] is store.get(other.key)["bootstrap"] is None
        owner.pod["spec"]["ephemeralContainers"] = [{"name": "debug"}]
        first.cancel(owner.key)
        assert store.pending_stops() == [owner.key]
        assert executor.cancel(owner.key)["state"] == "cancelling"
        assert not race(second, other)

    with ExitStack() as stack:
        store = stack.enter_context(closing(AttemptStore.from_environment(tmp_path)))
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        client = callback(stack)
        assert store.db.execute("SELECT attempt_id,state FROM worker_leases").fetchall() == [
            {"attempt_id": owner.key, "state": "REVOKED"}
        ]
        with pytest.raises(AttemptConflict, match="termination evidence"):
            store.mark_reclaimed(owner.key)
        pod = owner.pod
        pod["metadata"]["deletionTimestamp"] = owner.job["metadata"]["deletionTimestamp"]
        pod["status"]["containerStatuses"][0]["state"] = {"terminated": {"exitCode": 143}}
        assert not executor.reconcile(owner.key)["cleanup_complete"] and not race(client, other)
        pod["status"]["phase"] = "Failed"
        pod["status"]["containerStatuses"].pop()
        assert not executor.reconcile(owner.key)["cleanup_complete"] and not race(client, other)
        _exit(pod, 143, 0)
        pod["status"]["ephemeralContainerStatuses"] = [{"name": "debug", "state": {"running": {}}}]
        assert not executor.reconcile(owner.key)["cleanup_complete"] and not race(client, other)
        assert not store.db.execute("SELECT 1 FROM reclamation_evidence WHERE attempt_id=%s", (owner.key,)).fetchone()
        pod["status"]["ephemeralContainerStatuses"][0]["state"] = {
            "terminated": {"exitCode": 143, "reason": "Error", "message": "private detail"}
        }
        assert not executor.reconcile(owner.key)["cleanup_complete"] and not race(client, other)
        assert store.get(other.key)["pod_uid"] is None
        owner.job["metadata"]["finalizers"].remove("foregroundDeletion")
        stopped = executor.reconcile(owner.key)
        assert stopped["state"] == "cancelled" and stopped["cleanup_complete"]
        proof = store.db.execute("SELECT evidence FROM reclamation_evidence WHERE attempt_id=%s", (owner.key,)).fetchone()[0]
        assert (proof["job_uid"], proof["pod_uid"]) == (owner.job["metadata"]["uid"], owner.auth["pod_uid"])
        assert {row["name"]: row["exit"] for row in proof["containerStatuses"]} == {"worker": 143, "policy": 0}
        assert proof["ephemeralContainerStatuses"] == [{"name": "debug", "exit": 143, "reason": "Error"}]
        assert store.db.execute("SELECT reclaimed FROM task_attempts WHERE attempt_id=%s", (owner.key,)).fetchone()[0] is True
        assert not store.db.execute("SELECT 1 FROM publications").fetchone()
        # Explicitly exercise a fresh call, not an implicit worker retry on a rejected callback.
        executor.reconcile(other.key)
        assert start(client, other)
        active = store.db.execute("SELECT attempt_id FROM worker_leases WHERE state='ACTIVE'").fetchall()
        assert active == [{"attempt_id": other.key}]


def test_postgres_single_slot_waits_for_cpu_policy_and_reclaims_original_uid(pairs, postgres_credentials, tmp_path):
    with closing(AttemptStore.from_environment(tmp_path)) as store:
        store.db.execute(
            "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'",
            ([p.sha256 for p in pairs.config.profiles.values()],),
        )
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        key, job, pod, auth = cancel_with_policy_running(pairs, executor)
        request = executor.frozen_request(
            handler="service.native", profile_id="maniskill-rgb-sac", payload=pairs.payload
        )
        queued = store.accept_task("native", "cube", "cube", request)
        assert store.prepare_queued(pairs.config.namespace) is None

    with closing(AttemptStore.from_environment(tmp_path)) as store:
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        assert_no_publication(pairs, executor, key, auth)
        job["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
        assert not executor.reconcile(key)["cleanup_complete"]
        assert store.prepare_queued(pairs.config.namespace) is None
        waiting = store.task_detail(queued["id"], project="default")
        assert waiting["status"] == "QUEUED" and waiting["dispatch_blocker"] == "ACTIVE_POOL_FULL"
        assert waiting["attempts"] == []
        lease = store.db.execute("SELECT state FROM worker_leases WHERE attempt_id=%s", (key,)).fetchone()
        assert lease["state"] == "REVOKED"
        pod["status"]["phase"] = "Failed"
        pod["status"]["containerStatuses"][1]["state"] = {"terminated": {"exitCode": 0}}
        stopped = executor.reconcile(key)
        assert stopped["state"] == "cancelled" and stopped["cleanup_complete"]
        assert_no_publication(pairs, executor, key, auth)
        proof = store.db.execute("SELECT evidence FROM reclamation_evidence WHERE attempt_id=%s", (key,)).fetchone()[0]
        assert (proof["job_uid"], proof["pod_uid"]) == (job["metadata"]["uid"], auth["pod_uid"])
        assert {c["name"]: c["exit"] for c in proof["containerStatuses"]} == {"worker": 143, "policy": 0}
        assert not store.db.execute("SELECT 1 FROM result_candidates").fetchone()
        assert not store.db.execute("SELECT 1 FROM publications").fetchone()
        next_attempt = store.prepare_queued(pairs.config.namespace)
        assert next_attempt["task_id"] == queued["id"]
        other = executor.dispatch_attempt(next_attempt["attempt_id"])
        _, _, next_auth = assigned(pairs, executor, other)
        api = AttemptProtocol(store, pairs.config)
        assert api.start_worker(other["attempt_id"], evidence=pairs.bootstrap, **next_auth)["accepted"]


@pytest.mark.parametrize("outcome", ["Succeeded", "Failed", "init-failure"])
def test_postgres_ephemeral_input_release_waits_for_pod_claim_and_volume(pairs, postgres_credentials, tmp_path, outcome):
    config = replace(pairs.config, input_storage_classes={"maniskill-ppo": "scratch.example"})
    kube = pairs.kube
    kube.save("storageclasses", {"metadata": {"name": "scratch.example"}, "reclaimPolicy": "Delete"})
    with closing(AttemptStore.from_environment(tmp_path)) as store:
        store.db.execute(
            "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'",
            ([p.sha256 for p in config.profiles.values()],),
        )
        executor = ClusterExecutor(store, pairs.client, config)
        attempt = executor.submit(
            "native", "lift", handler="service.native", profile_id="maniskill-ppo", payload=pairs.payload
        )
        key = attempt["attempt_id"]
        job = kube.objects["jobs"][attempt["job_name"]]
        if outcome == "init-failure":
            pod = kube.pod(job)
            pod["status"] = {
                "phase": "Failed",
                "initContainerStatuses": [{"name": "stage", "state": {"terminated": {"exitCode": 2}}}],
            }
        else:
            _, pod, auth = assigned(pairs, executor, attempt)
            assert executor.start_worker(key, evidence=pairs.bootstrap, **auth)["accepted"]
            pod["status"]["phase"] = outcome
            worker, policy = pod["status"]["containerStatuses"]
            worker["state"] = {"terminated": {"exitCode": 0 if outcome == "Succeeded" else 9}}
            assert not executor.reconcile(key)["cleanup_complete"]
            with pytest.raises(AttemptFenced):
                store.authorize_delete(key, "Pod", pod["metadata"]["name"], auth["pod_uid"])
            policy["state"] = {"terminated": {"exitCode": 0}}

        name, uid = pod["metadata"]["name"], pod["metadata"]["uid"]
        template = job["spec"]["template"]["spec"]["volumes"][0]["ephemeral"]["volumeClaimTemplate"]
        claim = name + "-execution-inputs"
        kube.save("persistentvolumeclaims", {"metadata": {"name": claim, "labels": template["metadata"]["labels"]}})
        ref = {"namespace": config.namespace, "name": claim}
        kube.save("persistentvolumes", {"metadata": {"name": "input-volume"}, "spec": {"claimRef": ref}})
        request = executor.frozen_request(handler="service.native", profile_id="maniskill-rgb-sac", payload=pairs.payload)
        queued = store.accept_task("native", "cube", "cube", request)
        # Both the terminal Pod and the Job's terminal condition are needed before issuing DELETE.
        assert not executor.reconcile(key)["cleanup_complete"]
        assert "deletionTimestamp" not in kube.objects["pods"][name]["metadata"]
        assert store.pods(key)[0]["terminal"]
        for other_name, other_uid in [(name + "-other", uid), (name, uid + "-other")]:
            with pytest.raises(AttemptFenced):
                store.authorize_delete(key, "Pod", other_name, other_uid)
        condition = "Complete" if outcome == "Succeeded" else "Failed"
        job["status"] = {"conditions": [{"type": condition, "status": "True"}]}
        volumes = job["spec"]["template"]["spec"]["volumes"]
        claim_volume = volumes[0]
        volumes[0] = {"name": "execution-inputs", "emptyDir": {}}
        with pytest.raises(AttemptFenced, match="input volume"):
            executor.reconcile(key)
        assert not store.get(key)["cleanup_complete"]
        volumes[0] = claim_volume
        waiting = executor.reconcile(key)
        assert not waiting["cleanup_complete"] and "volume" in waiting["pending_reason"]
        assert kube.objects["pods"][name]["metadata"]["deletionTimestamp"]
        assert "deletionTimestamp" not in job["metadata"]
        assert store.prepare_queued(config.namespace) is None

    # Configuration may change during a restart. Keep the claim from the frozen manifest.
    with closing(AttemptStore.from_environment(tmp_path)) as store:
        executor = ClusterExecutor(store, pairs.client, pairs.config)
        for kind in ("pods", "persistentvolumeclaims"):
            kube.objects[kind].clear()
            assert not executor.reconcile(key)["cleanup_complete"]
            assert store.prepare_queued(config.namespace) is None
        kube.objects["persistentvolumes"].clear()
        stopped = executor.reconcile(key)
        # A successful process exit alone must never publish a missing worker result.
        assert stopped["cleanup_complete"] and stopped["state"] == "failed"
        if outcome == "Failed":
            assert "worker: exit 9" in stopped["last_error"]
        assert store.prepare_queued(config.namespace)["task_id"] == queued["id"]
