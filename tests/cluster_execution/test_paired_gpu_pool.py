"""Quota sizing, paired occupancy and PostgreSQL scheduling. No cluster or hardware."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from copy import deepcopy
import threading

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterProfile
from local_platform.cluster_execution.models import AttemptFenced
from scripts.dev import check_gpu_pair as check
from scripts.dev.configure_cluster_pools import capacity_plan
from tests.cluster_execution import test_gpu_grants as grants
from tests.cluster_execution import test_paired_gpu_dispatch as pair


candidate, controllers = pair.candidate, pair.profiles.controllers


def test_charge_one_card_two_replicas_one_pod_and_sum_of_cpu_memory(candidate):
    node, _, doc = candidate
    profile = pair.profile_for(doc, "simulator")
    node["metadata"]["name"] = "one"
    nodes = [node, {**node, "metadata": {**node["metadata"], "name": "two", "uid": "second"}}]

    def size(**quota):
        values = {"namespaceQuota": {"requests.nvidia.com/gpu": "0", **quota}}
        return capacity_plan(nodes, [profile], 0, 0, values=values)

    report = size(**{"requests.nvidia.com/gpu.shared": "4", "pods": "2", "requests.memory": "48Gi"})
    status = report["gpu_profiles"][profile.id]
    assert status["vram_mib"]["remaining"] == 0 and status["shared_units"] == 2
    assert status["required_slots"] == 1 and status["fitting_nodes"] == ["one", "two"]
    assert not report["serial_gpu"] and report["active_capacity"] == {"gpu": 2, "cpu": 0}
    assert all(n["allocatable"][check.SHARED] == "2" and n["gpu_jobs"] == 1 for n in report["nodes"])
    for key, limit in (("requests.nvidia.com/gpu.shared", "3"), ("requests.cpu", "11"),
                       ("requests.memory", "47Gi"), ("requests.ephemeral-storage", "15Gi"), ("count/pods", "1")):
        assert size(**{key: limit})["active_capacity"]["gpu"] == 1
    refused = size(**{"requests.nvidia.com/gpu.shared": "1"})
    assert refused["active_capacity"]["gpu"] == 0
    assert refused["gpu_profiles"][profile.id]["blocked_by"] == "site-or-quota-limit"


def test_shared_and_exclusive_nodes_cannot_substitute_for_each_other(candidate):
    node, _, document = candidate
    node["metadata"]["name"] = "shared"
    shared = pair.profile_for(document, "simulator")
    exclusive = ClusterProfile.from_dict({**document, "id": "separate"})
    dual = deepcopy(node)
    dual["metadata"].update(name="dual", uid="dual-uid")
    dual["metadata"]["labels"].update({check.MODE: "exclusive", "nvidia.com/gpu.count": "2",
                                       "nvidia.com/gpu.replicas": "1", "nvidia.com/gpu.sharing-strategy": "none"})
    for key in ("capacity", "allocatable"):
        resources = dual["status"][key]
        resources[check.GPU] = resources.pop(check.SHARED)
    report = capacity_plan([node, dual], [shared, exclusive], 0, 0)
    assert report["active_capacity"]["gpu"] == 3
    assert report["gpu_profiles"][exclusive.id]["fitting_nodes"] == ["dual"]
    assert report["gpu_profiles"][shared.id]["fitting_nodes"] == ["shared"]
    assert report["gpu_profiles"][exclusive.id]["required_slots"] == 2
    dual["status"]["allocatable"][check.GPU] = "1"
    report = capacity_plan([node, dual], [shared, exclusive], 0, 0)
    assert report["active_capacity"]["gpu"] == 1 and not report["serial_gpu"]
    assert report["gpu_profiles"][exclusive.id]["blocked_by"] == "no-fitting-node"


@pytest.mark.parametrize("role", ["policy", "simulator"])
def test_only_explicit_calibration_allows_a_paired_task_until_reclaimed(controllers, candidate, role):
    from local_platform.cluster_execution.ledger.scheduling import ActivePoolFull

    profile = pair.profile_for(candidate[2], role)
    first, second = controllers
    store = first.store
    base = first.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=first.profile.id)
    request = {**base, "requirements": profile.resources.to_dict(), "profile_id": profile.id,
               "profile_sha256": profile.sha256, "handler": "service.native", "image_digest": profile.image,
               "deadline_seconds": profile.wall_seconds, "profile_snapshot": profile.snapshot()}
    with store.unit_of_work() as work:
        early, late = [work.tasks.accept("default", "team", key, "test", key, request) for key in ("a", "b")]
    assert store.db.execute("SELECT sum(execution_pool_slots(spec)) FROM tasks").fetchone()[0] == 2
    update = "UPDATE execution_pools SET active_capacity=1,gpu_profile_digests=%s WHERE id='gpu'"
    for digests in (None, [], ["b" * 64]):
        store.db.execute(update, (digests,))
        assert not second.store.prepare_queued(first.config.namespace)
        assert store.task_detail(early["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
        with store.unit_of_work() as work, pytest.raises(ActivePoolFull, match="GPU_PROFILE_NOT_SIZED"):
            work.scheduler.reserve_active(work.tasks.get(early["id"]))
    store.db.execute(update, ([profile.sha256],))
    attempt = store.prepare_queued(first.config.namespace)
    assert attempt["task_id"] == early["id"]
    assert not second.store.prepare_queued(first.config.namespace)
    store.submission_started(attempt["attempt_id"])
    store.cancel(attempt["attempt_id"])
    with store.unit_of_work() as work, pytest.raises(ActivePoolFull, match="ACTIVE_POOL_FULL"):
        work.scheduler.reserve_active(work.tasks.get(late["id"]))
    assert not second.store.prepare_queued(first.config.namespace)
    store.mark_reclaimed(attempt["attempt_id"])
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == late["id"]


def test_postgres_competing_controllers_cannot_grant_two_tasks_the_same_pair(postgres_credentials, tmp_path, candidate):
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

    profile = pair.profile_for(candidate[2], "policy")
    proof = pair.pair_evidence(profile, "policy")
    start = threading.Barrier(2)

    def grant(store, request):
        start.wait(timeout=10)
        try:
            return grants.grant(store, request, proof)["accepted"]
        except AttemptFenced as exc:
            assert "GPU reservation" in str(exc)
            return False

    with ExitStack() as stack:
        stores = [stack.enter_context(closing(AttemptStore(
            tmp_path, database=PostgresAttemptDatabase(*postgres_credentials)))) for _ in range(2)]
        requests = [grants.prepared(store, "run-" + str(i), profile) for i, store in enumerate(stores)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = list(pool.map(grant, stores, requests))
        assert accepted.count(True) == 1
        loser = requests[accepted.index(False)]
        assert stores[0].get(loser[0])["bootstrap"] is None
        other = pair.pair_evidence(profile, "policy", grants.OTHER)
        assert grants.grant(stores[0], loser, other)["accepted"]
