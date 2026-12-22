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


candidate, controllers, base_rig, rig = pair.candidate, pair.profiles.controllers, pair.profiles.base_rig, pair.rig


def test_calibrated_gpu_nodes_restrict_submission_and_startup(candidate, rig, monkeypatch):
    from dataclasses import replace
    from local_platform.cluster_execution.gpu_placement import gpu_node_digest
    from local_platform.cluster_execution.models import ClusterUnavailable
    from local_platform.cluster_execution.profile_v2 import REQUIRED

    one, _, doc = candidate
    one["metadata"].update(name="one", uid="first")
    one["metadata"]["labels"]["nvidia.com/cuda.driver.rev"] = "11"
    two = deepcopy(one)
    two["metadata"].update(name="two", uid="second")
    one["status"]["allocatable"]["cpu"] = "7000m"
    profile = pair.profile_for(doc, "simulator")
    nodes = [one, two]
    plan = capacity_plan(iter(nodes), [profile], 1, 0)
    assert plan["gpu_profiles"][profile.id]["fitting_nodes"] == ["one"]
    chosen = {"one": gpu_node_digest(one)}
    executor = rig.executor
    executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                     callback_url="https://api/internal/v1")
    attempt = pair.shared_attempt(profile, doc["resources"])
    monkeypatch.setattr(rig.store, "manifest", lambda _: None)
    monkeypatch.setattr(rig.store, "gpu_node_bindings", lambda _: chosen, raising=False)
    monkeypatch.setattr(rig.client, "list_nodes", lambda **kwargs: nodes)
    submitted = executor._manifest(attempt)
    pod = deepcopy(submitted["spec"]["template"])
    assert pod["spec"].get("affinity", {}).get("nodeAffinity", {}).get(REQUIRED) == {
        "nodeSelectorTerms": [{"matchFields": [{"key": "metadata.name", "operator": "In", "values": ["one"]}]}],
    }
    assert plan["gpu_node_bindings"] == {profile.sha256: chosen}
    monkeypatch.setattr(rig.store, "manifest", lambda _: submitted)
    executor._validate_pod_spec(attempt, pod)
    del pod["spec"]["affinity"]
    with pytest.raises(AttemptFenced, match="affinity"):
        executor._validate_pod_spec(attempt, pod)

    def validate(name=None):
        executor._validate_placement(profile, assigned_node=name, attempt_id=attempt["attempt_id"])

    monkeypatch.setattr(rig.client, "get_priority_class", lambda _: {"preemptionPolicy": "Never"})
    validate()
    validate("one")
    with pytest.raises(ClusterUnavailable, match="calibrat"):
        validate("two")
    for field, key, change in [(one["metadata"], "uid", "recreated"),
                               (one["metadata"]["labels"], "nvidia.com/cuda.driver.rev", "12"),
                               (one["status"]["allocatable"], "cpu", "6")]:
        with monkeypatch.context() as patch:
            patch.setitem(field, key, change)
            for target in (None, "one"):
                with pytest.raises(ClusterUnavailable, match="calibrat"):
                    validate(target)
    # Another node with identical GPU labels may not substitute for the missing calibrated one.
    nodes.remove(one)
    with pytest.raises(ClusterUnavailable, match="calibrat"):
        validate()
    monkeypatch.setattr(rig.store, "manifest", lambda _: None)
    monkeypatch.setattr(rig.store, "gpu_node_bindings", lambda _: {})
    with pytest.raises(AttemptFenced, match="binding"):
        executor._manifest(attempt)



@pytest.mark.parametrize("reverse", [True, False])
def test_pool_limit_preserves_cpu_reserve_at_all_possible_gpu_destinations(candidate, reverse):
    from local_platform.execution_capacity.resources import Resources

    node, _, doc = candidate
    pair_profile = pair.profile_for(doc, "simulator")
    cpu = ClusterProfile("cpu", "img@sha256:" + "a" * 64, ("cpu.probe",), Resources(7, 1024, 0, 1024))
    nodes = [node, deepcopy(node)]
    for item, name, count in zip(nodes, ("a", "b"), ("12", "20")):
        item["metadata"].update(name=name, uid=name)
        item["status"]["allocatable"].update(cpu=count, memory="40Gi", **{"ephemeral-storage": "10Gi"})
    plan = capacity_plan(nodes[::-1] if reverse else nodes, [pair_profile, cpu], 6, 0, max_gpu_slots=1)
    assert set(plan["gpu_node_bindings"][pair_profile.sha256]) == {"a", "b"}
    assert plan["active_capacity"] == {"cpu": 1, "gpu": 1}
    assert plan["gpu_mode_capacity"][pair.MODE] == 1
    assert {item["node"]: item["gpu_jobs"] for item in plan["nodes"]} == {"a": 1, "b": 1}


def test_preflight_rejects_a_name_rule_that_cannot_be_rendered(candidate):
    from local_platform.cluster_execution.profile_v2 import REQUIRED

    node, _, document = candidate
    node["metadata"]["name"] = "one"
    term = {"matchFields": [{"key": "metadata.name", "operator": "In", "values": ["one", "two"]}]}
    document["placement"]["affinity"] = {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": [term]}}}
    profile = pair.profile_for(document, "simulator")
    with pytest.raises(ValueError, match="metadata.name"):
        capacity_plan([node], [profile], 0, 0)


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


def mixed_inventory(candidate):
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
    return node, dual, shared, exclusive


def test_shared_and_exclusive_nodes_cannot_substitute_for_each_other(candidate):
    node, dual, shared, exclusive = mixed_inventory(candidate)
    values = {"namespaceQuota": {"requests.nvidia.com/gpu": "2", "requests.nvidia.com/gpu.shared": "2"}}
    report = capacity_plan([node, dual], [shared, exclusive], 0, 0, values=values)
    assert report["gpu_mode_capacity"] == {"exclusive": 2, pair.MODE: 1}
    assert report["active_capacity"]["gpu"] == 3
    assert {key: set(nodes) for key, nodes in report["gpu_node_bindings"].items()} == {
        shared.sha256: {"shared"}, exclusive.sha256: {"dual"},
    }
    assert report["gpu_profiles"][exclusive.id]["fitting_nodes"] == ["dual"]
    assert report["gpu_profiles"][shared.id]["fitting_nodes"] == ["shared"]
    assert report["gpu_profiles"][exclusive.id]["required_slots"] == 2
    for cap in ("pods", "count/pods"):
        values["namespaceQuota"][cap] = "1"
        serialized = capacity_plan([node, dual], [shared, exclusive], 0, 0, values=values)
        assert serialized["serial_gpu"] and serialized["active_capacity"]["gpu"] == 1
        assert serialized["gpu_mode_capacity"] == {"exclusive": 1, pair.MODE: 1}
        assert all(not row["blocked_by"] for row in serialized["gpu_profiles"].values())
        del values["namespaceQuota"][cap]
    dual["status"]["allocatable"][check.GPU] = "1"
    report = capacity_plan([node, dual], [shared, exclusive], 0, 0)
    assert report["active_capacity"]["gpu"] == 1 and not report["serial_gpu"]
    assert report["gpu_profiles"][exclusive.id]["blocked_by"] == "no-fitting-node"
    assert set(report["gpu_node_bindings"]) == {shared.sha256}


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
    # An aggregate calibration predating per-mode limits cannot start shared work.
    assert not store.prepare_queued(first.config.namespace)
    assert store.task_detail(early["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    store.db.execute("UPDATE execution_pools SET exclusive_gpu_capacity=0, paired_gpu_capacity=1 WHERE id='gpu'")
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


@pytest.fixture
def calibrate_pool(postgres_credentials, monkeypatch, tmp_path, capsys):
    import json
    import sys
    from scripts.dev import configure_cluster_pools as pools

    path = tmp_path / "sizing.json"

    def apply(nodes, profiles, *, quota=None, reserve_cpu=0):
        values = {"namespaceQuota": quota or {}, "clusterConfiguration": {
            "schema": "sim-platform-cluster.v1", "namespace": "tests",
            "callback_url": "https://controller.tests.svc/internal/v1", "volumes": [], "artifact_backend": "s3",
            "profiles": [profile.snapshot() for profile in profiles],
        }}
        path.write_text(json.dumps(values))
        monkeypatch.setattr(pools.subprocess, "check_output", lambda cmd: json.dumps({"items": nodes}))
        monkeypatch.setattr(sys, "argv", ["sizing", "--kubeconfig", "unused", "--config", str(path),
                            "--node-selector", "pool=test", "--reserve-cpu", str(reserve_cpu), "--reserve-memory-mib", "0",
                            "--apply-to", str(postgres_credentials[0])])
        pools.main()
        return json.loads(capsys.readouterr().out)

    return apply


def enqueue_gpu_tasks(controller, entries):
    base = controller.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=controller.profile.id)
    queued = []
    with controller.store.unit_of_work() as work:
        for key, profile in entries:
            request = {**base, "requirements": profile.resources.to_dict(), "profile_id": profile.id,
                       "profile_sha256": profile.sha256, "handler": "service.native", "image_digest": profile.image,
                       "deadline_seconds": profile.wall_seconds, "profile_snapshot": profile.snapshot()}
            queued.append(work.tasks.accept("default", "team", key, "test", key, request))
    return queued


@pytest.mark.parametrize("same_card_first", [True, False])
def test_a_full_device_mode_does_not_block_the_next_task_for_other_nodes(
    controllers, candidate, same_card_first, calibrate_pool,
):
    from local_platform.cluster_execution.ledger.scheduling import ActivePoolFull

    first, second = controllers
    store = first.store
    node, dual, shared, exclusive = mixed_inventory(candidate)

    def resize():
        return calibrate_pool([node, dual], [shared, exclusive],
                              quota={"requests.nvidia.com/gpu": "2", "requests.nvidia.com/gpu.shared": "2"})

    report = resize()
    assert report["gpu_mode_capacity"] == {"exclusive": 2, pair.MODE: 1}
    current = store.db.execute("""SELECT active_capacity, exclusive_gpu_capacity, paired_gpu_capacity, gpu_node_bindings
                                  FROM execution_pools WHERE id='gpu'""").fetchone()
    assert [current[i] for i in range(3)] == [3, 2, 1]
    bindings = report["gpu_node_bindings"]
    assert current[3] == bindings and report["previous_gpu_node_bindings"] is None
    same, other = (shared, exclusive) if same_card_first else (exclusive, shared)
    early, blocked, independent = enqueue_gpu_tasks(first, [("first", same), ("blocked", same), ("independent", other)])
    # Neither selector nor reservation may bypass an incomplete calibration.
    store.db.execute("UPDATE execution_pools SET gpu_node_bindings='{}' WHERE id='gpu'")
    assert store.prepare_queued(first.config.namespace) is None
    assert store.task_detail(early["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    with store.unit_of_work() as work, pytest.raises(ActivePoolFull, match="GPU_PROFILE_NOT_SIZED"):
        work.scheduler.reserve_active(work.tasks.get(early["id"]))
    assert resize()["previous_gpu_node_bindings"] == {}
    active = store.prepare_queued(first.config.namespace)
    assert active["task_id"] == early["id"]
    assert second.store.gpu_node_bindings(active["attempt_id"]) == bindings[same.sha256]
    # Recreate the same named node. Only future attempts inherit the new identity.
    (node if same_card_first else dual)["metadata"]["uid"] = "recreated"
    resized = resize()
    assert resized["previous_gpu_node_bindings"] == bindings
    assert bindings[same.sha256] != resized["gpu_node_bindings"][same.sha256]
    assert store.gpu_node_bindings(active["attempt_id"]) == bindings[same.sha256]
    store.submission_started(active["attempt_id"])
    assert store.task_detail(blocked["id"], project="default")["dispatch_blocker"] == "ACTIVE_POOL_FULL"
    assert "dispatch_blocker" not in store.task_detail(independent["id"], project="default")
    with store.unit_of_work() as work, pytest.raises(ActivePoolFull, match="ACTIVE_POOL_FULL"):
        work.scheduler.reserve_active(work.tasks.get(blocked["id"]))
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == independent["id"]
    store.cancel(active["attempt_id"])
    assert store.prepare_queued(first.config.namespace) is None
    store.mark_reclaimed(active["attempt_id"])
    next_attempt = second.store.prepare_queued(first.config.namespace)
    assert next_attempt["task_id"] == blocked["id"]
    assert store.gpu_node_bindings(next_attempt["attempt_id"]) == resized["gpu_node_bindings"][same.sha256]


@pytest.mark.parametrize("destinations", [("a",), ("a", "b")])
def test_paired_tasks_skip_occupied_nodes_until_reclaimed(controllers, candidate, calibrate_pool, destinations):
    from local_platform.cluster_execution.ledger.scheduling import ActivePoolFull
    from local_platform.cluster_execution.profile_v2 import REQUIRED

    first, second = controllers
    store, namespace = first.store, first.config.namespace
    nodes = []
    for name in (*destinations, "free"):
        node = deepcopy(candidate[0])
        node["metadata"].update(name=name, uid="uid-" + name)
        nodes.append(node)

    def on(*names):
        doc = deepcopy(candidate[2])
        doc["id"] = "paired-" + "-".join(names)
        terms = [{"matchFields": [{"key": "metadata.name", "operator": "In", "values": [name]}]} for name in names]
        doc["placement"]["affinity"] = {"nodeAffinity": {REQUIRED: {"nodeSelectorTerms": terms}}}
        return pair.profile_for(doc, "simulator")

    owners = [on(name) for name in destinations]
    waiting = owners[0] if len(owners) == 1 else on(*destinations)
    flexible = on("a", "free")
    profiles = {p.id: p for p in (*owners, waiting, flexible)}
    report = calibrate_pool(nodes, profiles.values())
    assert report["gpu_mode_capacity"][pair.MODE] == len(nodes)
    entries = [(name, profile) for name, profile in zip(destinations, owners)]
    *early, blocked, independent = enqueue_gpu_tasks(first, [*entries, ("blocked", waiting), ("next", flexible)])
    running = [store.prepare_queued(namespace) for _ in owners]
    assert [row["task_id"] for row in running] == [row["id"] for row in early]
    attempt_id = running[0]["attempt_id"]
    store.submission_started(attempt_id)
    store.cancel(attempt_id)
    # Cancellation alone does not free a node. The pool still has room for one other task.
    assert second.store.task_detail(blocked["id"], project="default")["dispatch_blocker"] == "ACTIVE_POOL_FULL"
    with second.store.unit_of_work() as work:
        assert work.scheduler.next_task()["id"] == independent["id"]
        with pytest.raises(ActivePoolFull, match="ACTIVE_POOL_FULL"):
            work.scheduler.reserve_active(work.tasks.get(blocked["id"]))
    other = second.store.prepare_queued(namespace)
    assert other["task_id"] == independent["id"]
    assert set(store.gpu_node_bindings(other["attempt_id"])) == {"free"}
    store.mark_reclaimed(attempt_id)
    # Only the selected node is held by the flexible attempt.
    assert second.store.prepare_queued(namespace)["task_id"] == blocked["id"]


def test_two_controllers_freeze_distinct_nodes_for_flexible_pairs(controllers, candidate, calibrate_pool):
    from tests.cluster_execution.test_postgres_tasks import concurrent

    first, second = controllers
    namespace = first.config.namespace
    nodes = []
    for name in ("a", "b"):
        node = deepcopy(candidate[0])
        node["metadata"].update(name=name, uid="uid-" + name)
        nodes.append(node)
    profile = pair.profile_for(candidate[2], "simulator")
    plan = calibrate_pool(nodes, [profile])
    assert plan["gpu_node_slots"] == {"a": 1, "b": 1}
    queued = enqueue_gpu_tasks(first, [(name, profile) for name in ("first", "second", "third")])
    running = concurrent([lambda: first.store.prepare_queued(namespace), lambda: second.store.prepare_queued(namespace)])
    assert {row["task_id"] for row in running} == {row["id"] for row in queued[:2]}
    bound = [first.store.gpu_node_bindings(row["attempt_id"]) for row in running]
    assert all(len(nodes) == 1 for nodes in bound)
    assert {**bound[0], **bound[1]} == plan["gpu_node_bindings"][profile.sha256]
    assert second.store.prepare_queued(namespace) is None


@pytest.mark.parametrize("legacy", ["unbound", "multiple"])
def test_unresolved_legacy_placement_counts_until_reclaimed(controllers, candidate, calibrate_pool, legacy):
    import json

    first, second = controllers
    store, namespace = first.store, first.config.namespace
    nodes = []
    for name in ("a", "b"):
        node = deepcopy(candidate[0])
        node["metadata"].update(name=name, uid="uid-" + name)
        nodes.append(node)
    profile = pair.profile_for(candidate[2], "simulator")
    plan = calibrate_pool(nodes, [profile])
    early, waiting = enqueue_gpu_tasks(first, [("early", profile), ("late", profile)])
    # A partial calibration must yield the same result in queue selection and under the pool lock.
    store.db.execute("UPDATE execution_pools SET gpu_node_slots=gpu_node_slots-'b' WHERE id='gpu'")
    assert second.store.task_detail(early["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    with second.store.unit_of_work() as work:
        assert work.scheduler.next_task() is None
    calibrate_pool(nodes, [profile])
    active = store.prepare_queued(namespace)
    # Simulate an attempt already active before migrations 036/037 in the isolated database.
    old = None if legacy == "unbound" else json.dumps(plan["gpu_node_bindings"][profile.sha256])
    store.db.execute("UPDATE task_attempts SET gpu_node_bindings=%s::jsonb WHERE attempt_id=%s",
                     (old, active["attempt_id"]))
    assert second.store.prepare_queued(namespace) is None
    assert store.task_detail(waiting["id"], project="default")["dispatch_blocker"] == "ACTIVE_POOL_FULL"
    store.submission_started(active["attempt_id"])
    store.cancel(active["attempt_id"])
    assert second.store.prepare_queued(namespace) is None
    store.mark_reclaimed(active["attempt_id"])
    assert second.store.prepare_queued(namespace)["task_id"] == waiting["id"]


def test_exclusive_slots_follow_the_node_and_survive_recalibration(controllers, calibrate_pool):
    from local_platform.cluster_execution.ledger.scheduling import ActivePoolFull

    first, second = controllers
    store, namespace = first.store, first.config.namespace
    nodes, profiles = [], []
    for name in ("a", "b"):
        document = pair.profiles.cpu_profile(first.profile)
        document.update(id="single-" + name, handlers=["service.native"],
                        gpu_class={"product": "fixture", "memory_mib": 16384},
                        placement={"nodeSelector": {"rack": name}, "priorityClassName": "sim-batch"})
        document["resources"].update(cpu_slots=6, memory_mib=8192, gpu_memory_mib=4096, ephemeral_storage_mib=1024)
        profile = ClusterProfile.from_dict(document)
        profiles.append(profile)
        labels = {**profile.gpu_class.node_selector, "nvidia.com/gpu.memory": "16384", "nvidia.com/gpu.count": "2"}
        nodes.append({"metadata": {"name": name, "uid": "uid-" + name, "labels": labels},
                      "status": {"capacity": {"nvidia.com/gpu": "2"}, "conditions": [{"type": "Ready", "status": "True"}],
                                 "allocatable": {"nvidia.com/gpu": "2", "cpu": "12", "memory": "32Gi",
                                                 "pods": "6", "ephemeral-storage": "16Gi"}}})
    a, b = profiles
    # The kubelet could place two Pods on either node, but operators reserved six cores on each.
    plan = calibrate_pool(nodes, profiles, reserve_cpu=6)
    assert plan["gpu_node_slots"] == {"a": 1, "b": 1}
    assert plan["active_capacity"]["gpu"] == 2
    early, blocked, other = enqueue_gpu_tasks(first, [("first", a), ("wait", a), ("next", b)])
    # An old 036 pool with node identities but no budgets must be explicitly resized.
    store.db.execute("UPDATE execution_pools SET gpu_node_slots=NULL WHERE id='gpu'")
    assert second.store.prepare_queued(namespace) is None
    assert store.task_detail(early["id"], project="default")["dispatch_blocker"] == "GPU_PROFILE_NOT_SIZED"
    assert calibrate_pool(nodes, profiles, reserve_cpu=6)["previous_gpu_node_slots"] is None
    active = store.prepare_queued(namespace)
    assert active["task_id"] == early["id"]
    assert second.store.gpu_node_bindings(active["attempt_id"]) == plan["gpu_node_bindings"][a.sha256]
    with second.store.unit_of_work() as work:
        assert work.scheduler.next_task()["id"] == other["id"]
        with pytest.raises(ActivePoolFull, match="ACTIVE_POOL_FULL"):
            work.scheduler.reserve_active(work.tasks.get(blocked["id"]))
    assert second.store.prepare_queued(namespace)["task_id"] == other["id"]
    store.submission_started(active["attempt_id"])
    store.cancel(active["attempt_id"])
    roomier = calibrate_pool(nodes, profiles)
    assert roomier["previous_gpu_node_slots"] == plan["gpu_node_slots"]
    assert roomier["gpu_node_slots"] == {"a": 2, "b": 2}
    # The cancelled attempt keeps its slot. The second real card is now independently usable.
    assert second.store.prepare_queued(namespace)["task_id"] == blocked["id"]
    extra, = enqueue_gpu_tasks(first, [("still-waiting", a)])
    assert store.prepare_queued(namespace) is None
    store.mark_reclaimed(active["attempt_id"])
    assert second.store.prepare_queued(namespace)["task_id"] == extra["id"]
