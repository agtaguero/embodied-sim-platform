"""No live device, Kubernetes credentials, database or cluster admission are used."""

from copy import deepcopy
import json
import sys

import pytest

from local_platform.cluster_execution.artifact_store.simpler_inputs import LAYOUT
from local_platform.cluster_execution.configuration import ClusterProfile
from scripts.dev import audit_gpu_pair, check_gpu_pair as check


@pytest.fixture
def candidate():
    ref = {"ref": "artifact://default/00000000-0000-4000-8000-000000000001@1", "sha256": "c" * 64}
    peer = {"cpu_slots": 2, "memory_mib": 8192, "gpu_memory_mib": 4096, "ephemeral_storage_mib": 2048}
    profile = {
        "schema": "sim-platform-profile.v2",
        "id": "octo-small",
        "image": "registry/octo@sha256:" + "a" * 64,
        "handlers": ["service.native_preflight", "service.native"],
        "model_artifact": ref,
        "source_artifact": {**ref, "layout": LAYOUT, "file_count": 599, "expanded_bytes": 324975718},
        "gpu_class": {"product": "fixture", "memory_mib": 20480},
        "resources": {"cpu_slots": 6, "memory_mib": 24576, "gpu_memory_mib": 16384, "ephemeral_storage_mib": 8192},
        "topology": {"kind": "policy-simulator", "adapter": "octo-simpler", "checkpoint_id": "octo-small",
                     "simulator_image": "registry/simpler@sha256:" + "b" * 64, "simulator_resources": peer},
        "identity": {"run_as_user": 1000, "run_as_group": 1000, "fs_group": 1000},
        "budgets": {"queue_wait_seconds": 7, "startup_seconds": 12, "wall_seconds": 16,
                    "termination_seconds": 4, "finalize_seconds": 6},
        "placement": {"nodeSelector": {"pool": "test"}, "priorityClassName": "batch"},
    }
    labels = {
        "pool": "test", check.MODE: "paired-time-slicing", "nvidia.com/gpu.product": "fixture",
        "nvidia.com/gpu.count": "1", "nvidia.com/gpu.memory": "24576", "nvidia.com/gpu.replicas": "2",
        "nvidia.com/gpu.sharing-strategy": "time-slicing",
    }
    node = {
        "kind": "Node",
        "metadata": {"uid": "node-uid", "labels": labels},
        "status": {"conditions": [{"type": "Ready", "status": "True"}],
                   "capacity": {check.SHARED: "2"},
                   "allocatable": {check.SHARED: "2", "pods": "110", "cpu": "6000m", "memory": "24Gi", "ephemeral-storage": "8Gi"}},
    }
    plugin = {"version": "v1", "sharing": {"timeSlicing": {
        "renameByDefault": True, "failRequestsGreaterThanOne": True,
        "resources": [{"name": "nvidia.com/gpu", "replicas": 2}]}}}
    return node, plugin, profile


def test_projection_preserves_exclusive_profile_and_does_not_admit(candidate):
    before = deepcopy(candidate)
    report = check.inspect_pair(*candidate, 4096)
    assert candidate == before and report["admission"] is False
    assert report["vram_mib"]["remaining"] == 0
    assert report["vram_mib"]["primary"] == 12288
    assert report["replicas_per_container"] == {"primary": 1, "simulator": 1}
    exclusive = ClusterProfile.from_dict(candidate[2])
    assert report["exclusive_profile_sha256"] == exclusive.sha256
    with pytest.raises(ValueError):
        exclusive.gpu_class.verified_device_count(candidate[0])
    with pytest.raises(ValueError, match="1 MiB"):
        check.inspect_pair(*candidate, 4097)


@pytest.mark.parametrize(("key", "value"), [
    ("nvidia.com/gpu.count", "2"), ("nvidia.com/gpu.replicas", "3"),
    ("nvidia.com/gpu.sharing-strategy", "mps"), ("nvidia.com/mig.strategy", "mixed"),
    ("nvidia.com/gpu.product", "other"), ("nvidia.com/gpu.memory", "20000"),
    ("pool", "other"), (check.MODE, "exclusive"),
])
def test_mixed_or_missing_pool_evidence_is_rejected(candidate, key, value):
    candidate[0]["metadata"]["labels"][key] = value
    with pytest.raises(ValueError):
        check.inspect_pair(*candidate, 512)


@pytest.mark.parametrize(("key", "value"), [
    (check.GPU, "1"), (check.SHARED, "1"), ("nvidia.com/mig-1g.5gb", "1"),
    ("cpu", "5999m"), ("memory", "23Gi"), ("ephemeral-storage", "8191Mi"),
])
def test_allocatable_cannot_use_capacity_or_other_node(candidate, key, value):
    candidate[0]["status"]["allocatable"][key] = value
    with pytest.raises(ValueError):
        check.inspect_pair(*candidate, 512)


@pytest.mark.parametrize("key", ["renameByDefault", "failRequestsGreaterThanOne", "resources"])
def test_unrestricted_plugin_rejected(candidate, key):
    candidate[1]["sharing"]["timeSlicing"].pop(key)
    with pytest.raises(ValueError, match="two renamed"):
        check.inspect_pair(*candidate, 512)


@pytest.mark.parametrize("uid", [True, 123, " "])
def test_proposal_requires_an_actual_node_identity(candidate, uid):
    candidate[0]["metadata"]["uid"] = uid
    with pytest.raises(ValueError, match="Ready node"):
        check.inspect_pair(*candidate, 512)


def test_single_gpu_consumer_stays_exclusive(candidate):
    profile = candidate[2]
    profile["topology"] = "single-worker"
    with pytest.raises(ValueError, match="paired"):
        check.inspect_pair(*candidate, 512)
    profile.update(topology={"kind": "policy-simulator", "adapter": "pi05-libero",
                            "simulator_image": "registry/libero@sha256:" + "b" * 64,
                            "simulator_resources": {"cpu_slots": 1, "memory_mib": 1024,
                                                    "ephemeral_storage_mib": 1024, "gpu_memory_mib": 0}},
                   qualification={"vla": {"algorithms": ["pi05-libero"]}})
    profile["source_artifact"]["layout"] = "libero-native/libero-vla-default.v1"
    with pytest.raises(ValueError, match="Single GPU"):
        check.inspect_pair(*candidate, 512)


def pod(name, *, host="workstation", namespace="validation", phase="Running"):
    return {
        "metadata": {"name": name, "uid": namespace + "-" + name, "namespace": namespace},
        "spec": {"nodeName": host, "containers": [
            {"name": "primary", "resources": {"limits": {check.SHARED: "1"}}},
            {"name": "simulator", "resources": {"requests": {check.SHARED: 1}}},
        ]},
        "status": {"phase": phase},
    }


def inventory(*items):
    return {"kind": "PodList", "apiVersion": "v1", "metadata": {"resourceVersion": "v10"}, "items": list(items)}


def test_device_occupancy_never_proves_exclusive_access(candidate, capsys, monkeypatch, tmp_path):
    node, plugin, profile = candidate
    node["metadata"]["name"] = "workstation"
    old = pod("job", namespace="old")
    old["metadata"]["deletionTimestamp"] = "2026-10-01T01:02:03Z"
    done = pod("done", phase="Failed")
    done["status"]["containerStatuses"] = [
        {"name": c["name"], "state": {"terminated": {"exitCode": 143}}} for c in done["spec"]["containers"]]
    partial = pod("partial", phase="Failed")
    partial["status"]["containerStatuses"] = done["status"]["containerStatuses"][:1]
    current = pod("job", namespace="another-namespace")
    current["spec"]["containers"][0]["env"] = [{"name": "TEST", "value": "redact-fixture"}]
    data = inventory(old, current, done, partial, pod("waiting", host="", phase="Pending"),
                     pod("elsewhere", host="different"))
    before = deepcopy(data)
    args = ["check", "--reserve-vram-mib", "1024"]
    for option, document in zip(("node", "plugin", "profile", "pod-inventory"), (node, plugin, profile, data)):
        path = tmp_path / option
        path.write_text(json.dumps(document))
        args.extend(["--" + option, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    check.main()
    text = capsys.readouterr().out
    result = json.loads(text)
    assert "redact-fixture" not in text and "another-namespace" not in text
    assert not result["admission"] and result["occupancy"] == {
        "pod_list_version": "v10", "state": "device-requests-observed", "bound_blockers": 3,
        "pods": {"active": 1, "unconfirmed": 1, "deleting": 1, "unassigned": 1, "completed": 1,
                 "pending_exclusive_pool": 0},
    }
    assert result == check.inspect_pair(*candidate, 1024, pod_inventory=data)
    assert before == data
    assert check.inspect_pair(*candidate, 1024)["occupancy"] == {"state": "not-checked"}
    clear = check.inspect_pair(*candidate, 1024, pod_inventory=inventory(done))
    assert clear["occupancy"]["bound_blockers"] == 0 and clear["admission"] is False


@pytest.mark.parametrize("source", [
    "init", "resize", "claims", "request", "limit", "overhead", "pod", "ephemeral", "mig", "cpu", "done-unknown",
])
def test_init_and_unconfirmed_device_requests_are_included(candidate, source):
    node, _, _ = candidate
    node["metadata"]["name"] = "workstation"
    row = pod("unusual", phase="Pending")
    spec = row["spec"]
    spec["containers"] = [{"name": "main", "resources": {"requests": {"cpu": "10m"}}}]
    gpu_request = {"limits": {check.SHARED: 1}}
    if source in {"init", "ephemeral"}:
        spec[source + "Containers"] = [{"name": source, "resources": gpu_request}]
    elif source == "resize":
        row["status"]["containerStatuses"] = [{"name": "main", "allocatedResources": {check.GPU: 1}}]
    elif source == "claims":
        spec["resourceClaims"] = [{"name": "unknown-device"}]
    elif source in {"request", "limit"}:
        spec["containers"][0]["resources"][source + "s"] = {check.GPU: 1}
    elif source == "overhead":
        spec["overhead"] = {check.SHARED: "1"}
    elif source == "pod":
        spec["resources"] = gpu_request
    elif source == "mig":
        spec["resources"] = {"requests": {"nvidia.com/mig-1g.5gb": "1"}}
    elif source == "done-unknown":
        spec["resources"] = gpu_request
        row["status"] = {"phase": "Failed", "containerStatuses": [{"name": "main", "state": {
            "terminated": {"reason": "ContainerStatusUnknown", "exitCode": 137}}}]}
    assert check.inspect_pods(node, inventory(row))["bound_blockers"] == int(source != "cpu")


@pytest.mark.parametrize("bad", [
    "continued", "remaining", "kind", "scoped", "version", "node", "uid", "duplicate-name", "containers", "resources",
])
def test_incomplete_or_ambiguous_pod_inventory_is_rejected(candidate, bad):
    node, _, _ = candidate
    node["metadata"]["name"] = "workstation"
    first, second = pod("first"), pod("second")
    listing = inventory(first, second)
    if bad == "continued":
        listing["metadata"]["continue"] = "next"
    elif bad == "remaining":
        listing["metadata"]["remainingItemCount"] = 1
    elif bad == "kind":
        listing["kind"] = "List"
    elif bad == "scoped":
        listing["metadata"]["namespace"] = "validation"
    elif bad == "version":
        listing["metadata"].clear()
    elif bad == "node":
        node["metadata"].pop("name")
    elif bad == "uid":
        first["metadata"]["uid"] = second["metadata"]["uid"]
    elif bad == "duplicate-name":
        first["metadata"]["name"] = second["metadata"]["name"]
    elif bad == "containers":
        first["spec"]["containers"].clear()
    elif bad == "resources":
        first["spec"]["containers"][0]["resources"]["limits"] = []
    with pytest.raises(ValueError):
        check.inspect_pair(*candidate, 256, pod_inventory=listing)


def test_cli_only_reads_offline_inputs(candidate, tmp_path, monkeypatch, capsys):
    argv = ["check_gpu_pair", "--reserve-vram-mib", "512"]
    for key, value in zip(("node", "plugin", "profile"), candidate):
        path = tmp_path / key
        path.write_text(json.dumps(value))
        argv.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    check.main()
    assert json.loads(capsys.readouterr().out)["admission"] is False
    (tmp_path / "plugin").write_text("{}")
    with pytest.raises(SystemExit) as error:
        check.main()
    assert error.value.code == 2


def test_explicit_topology_constraints_are_never_lost(candidate):
    candidate[2]["placement"]["nodeSelector"]["nvidia.com/gpu.count"] = "2"
    with pytest.raises(ValueError, match="one-card"):
        check.inspect_pair(*candidate, 512)


@pytest.mark.parametrize("path", ["unschedulable", "taints", "not-ready", "mps", "empty-reserve"])
def test_incomplete_capacity_evidence_is_rejected(candidate, path):
    node, plugin, _ = candidate
    if path == "not-ready":
        node["status"]["conditions"].clear()
    elif path == "taints":
        node["spec"] = {"taints": [{"effect": "NoExecute"}]}
    elif path == "mps":
        plugin["sharing"]["mps"] = {}
    elif path == "unschedulable":
        node["spec"] = {"unschedulable": True}
    with pytest.raises(ValueError):
        check.inspect_pair(*candidate, 0 if path == "empty-reserve" else 512)


def cpu_pod(name, **options):
    row = pod(name, **options)
    row["spec"]["containers"] = [{"name": "cpu", "resources": {"requests": {
        "cpu": "1", "memory": "1Gi", "ephemeral-storage": "1Mi",
    }}}]
    return row


def headroom(candidate, *items, trial=None):
    candidate[0]["metadata"]["name"] = "workstation"
    quota = check.inspect_trial_quota(*trial) if trial else None
    result = check.inspect_pair(*candidate, 4096, pod_inventory=inventory(*items), trial_quota=quota)
    assert result["admission"] is result["request_headroom"]["admission"] is False
    return result["request_headroom"]


def test_cpu_only_pods_use_node_budget_until_exit_is_confirmed(candidate):
    running = cpu_pod("busy", namespace="unrelated")
    deleting = cpu_pod("old")
    deleting["metadata"]["deletionTimestamp"] = "2026-10-01T01:02:03Z"
    done = cpu_pod("done", phase="Succeeded")
    done["status"]["containerStatuses"] = [{"name": "cpu", "state": {"terminated": {"exitCode": 0}}}]
    result = headroom(candidate, running, deleting, done, cpu_pod("another", host="elsewhere"),
                      cpu_pod("waiting", host="", phase="Pending"))
    assert result["state"] == "blocked" and result["bound_pods"] == 2 and result["unassigned_pods"] == 1
    assert result["blocked_by"] == ["cpu", "ephemeral-storage", "memory"]
    assert result["resources"]["cpu"]["remaining_after_trial"] == -2000
    assert result["resources"]["memory"]["requested"] == 2 * 2**30
    assert result["resources"]["ephemeral-storage"]["requested"] == 2 * 2**20
    done["status"]["containerStatuses"].clear()
    assert "unconfirmed-pod-exit" in headroom(candidate, done)["unknown"]


def test_node_pod_slot_capacity_applies_even_without_cpu_or_gpu_requests(candidate):
    other = cpu_pod("best-effort")
    del other["spec"]["containers"][0]["resources"]
    capacity = candidate[0]["status"]["allocatable"]
    capacity["pods"] = "1"
    assert headroom(candidate, other)["blocked_by"] == ["node-pod-capacity"]
    capacity["pods"] = "2"
    result = headroom(candidate, other)
    assert result["state"] == "fits-snapshot-requests" and result["allocatable_pods"] == 2
    del capacity["pods"]
    assert headroom(candidate, other)["unknown"] == ["node-pod-capacity"]
    capacity["pods"] = "1.5"
    with pytest.raises(ValueError, match="whole node Pod capacity"):
        headroom(candidate)


def test_remaining_requests_include_init_peak_sidecars_and_overhead_exactly_once(candidate):
    def container(name, cpu, memory, ephemeral):
        return {"name": name, "resources": {"requests": {
            "cpu": cpu, "memory": memory, "ephemeral-storage": ephemeral}}}

    row = cpu_pod("pipeline")
    row["spec"].update(
        initContainers=[container("early", "800m", "3Gi", "1Gi"),
                        dict(container("sidecar", "400m", "1Gi", "256Mi"), restartPolicy="Always"),
                        container("late", "1", "1Gi", "768Mi")],
        containers=[container("one", "500m", "1Gi", "1Gi"), container("two", "250m", "512Mi", "1Gi")],
        overhead={"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "64Mi"},
    )
    capacity = candidate[0]["status"]["allocatable"]
    capacity.update(cpu="7500m", memory="27776Mi", **{"ephemeral-storage": "10560Mi"})
    result = headroom(candidate, row)
    assert result["state"] == "fits-snapshot-requests"
    assert all(item["remaining_after_trial"] == 0 for item in result["resources"].values())
    capacity["ephemeral-storage"] = str(10560 * 2**20 - 1)
    assert headroom(candidate, row)["blocked_by"] == ["ephemeral-storage"]


@pytest.mark.parametrize("kind", ["allocated", "current", "unsupported", "pod-level", "resize", "pending-resize"])
def test_unknown_bound_usage_is_not_available_capacity(candidate, kind):
    row = cpu_pod("uncertain")
    if kind == "allocated":
        row["status"]["containerStatuses"] = [{"name": "cpu", "allocatedResources": {"cpu": "2"}}]
    elif kind == "current":
        row["status"]["containerStatuses"] = [{"name": "cpu", "resources": {"requests": {"memory": "4Gi"}}}]
    elif kind == "unsupported":
        row["spec"]["overhead"] = {"cpu": "invalid"}
    elif kind == "pod-level":
        row["spec"]["resources"] = {"requests": {"cpu": "2"}}
    elif kind == "resize":
        row["status"]["resize"] = "InProgress"
    elif kind == "pending-resize":
        row["status"]["conditions"] = [{"type": "PodResizePending", "status": "True"}]
    result = headroom(candidate, row)
    assert result["state"] == "unknown" and result["unknown"] == ["unresolved-bound-requests"]
    assert all(item["remaining_after_trial"] is None for item in result["resources"].values())


def test_active_and_unbound_device_contention_remain_distinct(candidate):
    assert headroom(candidate, pod("running"))["blocked_by"] == ["bound-device-requests"]
    result = headroom(candidate, pod("pending", host="", phase="Pending"))
    assert result["state"] == "unknown" and result["unknown"] == ["unassigned-device-requests"]
    assert result["bound_pods"] == 0
    assert check.inspect_pair(*candidate, 4096)["request_headroom"]["unknown"] == ["pod-inventory"]
    candidate[2]["placement"]["runtimeClassName"] = "gpu-runtime"
    assert headroom(candidate)["unknown"] == ["trial-runtime-overhead"]


def exclusive_waiter():
    row = pod("queued", host="", namespace="other-pool", phase="Pending")
    del row["spec"]["nodeName"]
    row["spec"]["nodeSelector"] = {check.MODE: "exclusive"}
    row["status"]["conditions"] = [{"type": "PodScheduled", "status": "False"}]
    for item in row["spec"]["containers"]:
        item["resources"] = {"requests": {check.GPU: "1"}, "limits": {check.GPU: "1"}}
    return row


@pytest.mark.parametrize("gpu_peer", [True, False])
def test_pending_whole_gpu_pod_requires_an_explicitly_different_pool(candidate, gpu_peer):
    node = candidate[0]
    node["metadata"]["name"] = "workstation"
    waiting = exclusive_waiter()
    if not gpu_peer:
        waiting["spec"]["containers"][1]["resources"] = {"requests": {"cpu": "1"}}
        waiting["spec"]["containers"][0]["resources"].pop("requests")
    waiting["spec"]["initContainers"] = [{"name": "stage-inputs", "resources": {"limits": {"memory": "8Gi"}}}]
    before = deepcopy(waiting)
    result = check.inspect_pair(*candidate, 4096, pod_inventory=inventory(waiting))
    assert result["request_headroom"]["state"] == "fits-snapshot-requests"
    assert result["request_headroom"]["unassigned_pods"] == 1
    assert result["occupancy"]["pods"]["pending_exclusive_pool"] == 1
    assert result["occupancy"]["pods"]["unassigned"] == 0
    assert not result["admission"] and waiting == before
    del node["metadata"]["labels"][check.MODE]
    assert check.inspect_pods(node, inventory(waiting))["pods"]["unassigned"] == 1


def test_other_pool_selector_does_not_waive_dedicated_namespace_limits(candidate, trial):
    waiting = exclusive_waiter()
    waiting["metadata"]["namespace"] = trial[1]["workloadNamespace"]
    result = headroom(candidate, waiting, trial=trial)
    assert result["blocked_by"] == ["trial-namespace-live-pods"]
    assert result["trial_namespace"] == {"objects": 1, "live": 1}


@pytest.mark.parametrize("fault", [
    "no-selector", "deleting", "bound", "mixed", "claims", "init", "mig", "assigned", "unknown", "nominated",
    "other-scheduler", "invalid-count", "custom-device",
])
def test_ambiguous_or_bound_whole_card_requests_still_count(candidate, fault):
    waiting = exclusive_waiter()
    spec = waiting["spec"]
    if fault == "no-selector":
        spec.pop("nodeSelector")
    elif fault == "deleting":
        waiting["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
    elif fault == "bound":
        spec["nodeName"] = "workstation"
    elif fault == "mixed":
        spec["containers"][0]["resources"]["limits"][check.SHARED] = 1
    elif fault == "claims":
        spec["resourceClaims"] = [{"name": "gpu"}]
    elif fault == "init":
        spec["initContainers"] = [{"name": "init", "resources": {"limits": {check.SHARED: "1"}}}]
    elif fault == "mig":
        spec["containers"][0]["resources"]["requests"]["nvidia.com/mig-1g.5gb"] = "1"
    elif fault == "assigned":
        waiting["status"]["containerStatuses"] = [{"name": "primary", "allocatedResources": {check.GPU: "1"}}]
    elif fault == "unknown":
        waiting["status"]["phase"] = "Unknown"
    elif fault == "other-scheduler":
        spec["schedulerName"] = "custom"
    elif fault == "invalid-count":
        spec["containers"][0]["resources"]["requests"][check.GPU] = "2"
    elif fault == "custom-device":
        spec["containers"][0]["resources"]["limits"]["example.com/other"] = "1"
    else:
        waiting["status"]["nominatedNodeName"] = "workstation"
    result = headroom(candidate, waiting)
    if fault == "bound":
        assert result["blocked_by"] == ["bound-device-requests"]
    else:
        assert result["unknown"] == ["unassigned-device-requests"]


@pytest.fixture
def trial(candidate):
    values = {
        "workloadNamespace": "test-trial", "clusterConfiguration": {"namespace": "test-trial"},
        "namespaceQuota": {"pods": 1, "requests." + check.GPU: 0, "requests." + check.SHARED: "2",
                           "requests.ephemeral-storage": "8192Mi", "limits.ephemeral-storage": "8Gi"},
        "workerQuota": {"priorityClasses": ["batch"],
                        "hard": {"pods": 1, "requests.cpu": "6000m", "limits.cpu": "6",
                                 "requests.memory": "24Gi", "limits.memory": "24576Mi"}},
    }
    priority = {"kind": "PriorityClass", "apiVersion": "scheduling.k8s.io/v1", "metadata": {"name": "batch"},
                "value": 100, "preemptionPolicy": "Never"}
    return candidate[2], values, priority, ["production"]


def test_trial_uses_one_pod_and_both_gpu_shares_without_changing_the_profile(trial, candidate):
    before = deepcopy(trial)
    result = check.inspect_trial_quota(*trial)
    assert result["state"] == "fits-static-quota" and result["admission"] is False
    assert result["pods"] == 1 and result["blocked_by"] == result["missing_metrics"] == []
    budget = check.inspect_pair(*candidate, 4096)
    for key in ("exclusive_profile_sha256", "replicas_per_container", "shared_resource"):
        assert result[key] == budget[key]
    assert trial == before
    trial[3].append("test-trial")
    trial[1]["namespaceQuota"]["requests." + check.SHARED] = "0"
    assert check.inspect_trial_quota(*trial)["blocked_by"] == [
        "namespaceQuota.requests." + check.SHARED, "protected-namespace"
    ]


@pytest.mark.parametrize("scoped,key,value", [
    (False, "requests." + check.SHARED, 1), (False, "requests." + check.SHARED, 3),
    (False, "requests." + check.GPU, 1), (False, "count/pods", 0), (True, "pods", 0),
    (False, "limits.ephemeral-storage", "8191Mi"), (False, "cpu", 5),
    (True, "requests.cpu", "5999m"), (True, "limits.memory", "24575Mi"),
])
def test_trial_respects_each_scoped_and_global_limit(trial, scoped, key, value):
    group = "workerQuota.hard" if scoped else "namespaceQuota"
    hard = trial[1]["workerQuota"]["hard"] if scoped else trial[1]["namespaceQuota"]
    hard[key] = value
    assert check.inspect_trial_quota(*trial)["blocked_by"] == [group + "." + key]


def test_trial_distinguishes_missing_quota_from_insufficient_or_invalid_quota(trial):
    _, values, priority, protected = trial
    del values["namespaceQuota"]["requests." + check.GPU]
    report = check.inspect_trial_quota(*trial)
    assert report["state"] == "insufficient-evidence" and report["missing_metrics"] == ["requests." + check.GPU]
    priority.update(preemptionPolicy="PreemptLowerPriority")
    values["workerQuota"]["priorityClasses"] = ["other"]
    assert check.inspect_trial_quota(*trial)["blocked_by"] == ["priority-class", "unmatched-worker-priority"]
    values["namespaceQuota"]["requests." + check.GPU] = "1.5"
    with pytest.raises(ValueError, match="whole number"):
        check.inspect_trial_quota(*trial)
    protected.clear()
    with pytest.raises(ValueError, match="protected"):
        check.inspect_trial_quota(*trial)


def test_trial_charges_only_the_effective_input_storage_class_with_headroom(trial):
    document, values, _, _ = trial
    values["clusterConfiguration"]["input_storage_classes"] = {document["id"]: "test-fast"}
    quotas = values["namespaceQuota"]
    quotas["other.storageclass.storage.k8s.io/requests.storage"] = "0"
    quotas["persistentvolumeclaims"] = 1
    assert check.inspect_trial_quota(*trial)["missing_metrics"] == ["requests.storage"]
    key = "test-fast.storageclass.storage.k8s.io/requests.storage"
    quotas[key] = "9011Mi"
    assert check.inspect_trial_quota(*trial)["blocked_by"] == ["namespaceQuota." + key]
    quotas[key] = "9012Mi"
    assert check.inspect_trial_quota(*trial)["state"] == "fits-static-quota"


def replica_site(values, profile):
    key = profile["id"]
    config = values["clusterConfiguration"]
    config.update(schema="sim-platform-cluster.v1", callback_url="https://controller.example/internal/v1",
                  profiles=[profile], volumes=[], artifact_backend="s3", model_input_claims={key: "weights"},
                  evaluation_input_replicas={key: {"claim": "scenes", "model": "2" * 64, "source": "3" * 64}})
    return config


@pytest.mark.parametrize("fault", ["partial-site", "wrong-profile", "missing-weights"])
def test_trial_replica_requires_the_matching_site_and_claims(trial, fault):
    document, values, _, _ = trial
    config = replica_site(values, deepcopy(document))
    if fault == "partial-site":
        del config["volumes"]
    elif fault == "wrong-profile":
        config["profiles"][0]["budgets"]["wall_seconds"] += 1
    else:
        del config["model_input_claims"]
    with pytest.raises(ValueError, match="complete cluster|selected profile|read-only model claim"):
        check.inspect_trial_quota(*trial)


def test_only_complete_replicas_remove_the_ephemeral_claim_from_both_quota_checks(trial, candidate):
    from scripts.dev.configure_cluster_pools import capacity_plan
    from tests.cluster_execution.test_paired_gpu_dispatch import shared

    document, values, _, _ = trial
    config = replica_site(values, document)
    key = document["id"]
    config["input_storage_classes"] = {key: "fast"}
    values["namespaceQuota"].update({"fast.storageclass.storage.k8s.io/requests.storage": "0",
                                     "persistentvolumeclaims": 0})
    node, _, _ = candidate
    node["metadata"]["name"] = "one"

    def size():
        site = deepcopy(values)
        pair = shared(document)
        site["clusterConfiguration"]["profiles"] = [pair]
        return capacity_plan([node], [ClusterProfile.from_dict(pair)], 0, 0, values=site)

    assert check.inspect_trial_quota(*trial)["state"] == "fits-static-quota"
    report = size()
    assert report["active_capacity"]["gpu"] == 1
    assert all(row["per_gpu_slot"] == "0" for row in report["quotas"] if "storageclass" in row["key"])
    assert config["input_storage_classes"] == {key: "fast"}
    del config["evaluation_input_replicas"][key]["source"]
    with pytest.raises(ValueError, match="seal every"):
        check.inspect_trial_quota(*trial)
    with pytest.raises(ValueError, match="seal every"):
        size()
    # A model-only PVC still requires per-attempt staging for the other inputs.
    del config["evaluation_input_replicas"]
    assert check.inspect_trial_quota(*trial)["state"] == "blocked"
    assert size()["active_capacity"]["gpu"] == 0


def test_trial_cli_requires_all_evidence_together(candidate, trial, tmp_path, monkeypatch, capsys):
    candidate[0]["metadata"]["name"] = "workstation"
    argv = ["trial", "--reserve-vram-mib", "4096"]
    for key, obj in zip(("node", "plugin", "profile", "trial-values", "priority-class"), (*candidate, *trial[1:3])):
        path = tmp_path / key
        path.write_text(json.dumps(obj))
        argv.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        check.main()
    argv.extend(["--protect-namespace", "production", "--protect-namespace", "test-trial"])
    check.main()
    result = json.loads(capsys.readouterr().out)
    assert not result["admission"] and result["trial_quota"]["blocked_by"] == ["protected-namespace"]
    assert result["request_headroom"]["state"] == "unknown"
    listing = tmp_path / "pod-inventory"
    listing.write_text(json.dumps(inventory(cpu_pod("busy", namespace="test-trial"))))
    argv[-2:] = ["--pod-inventory", str(listing)]
    check.main()
    result = json.loads(capsys.readouterr().out)
    assert not result["admission"] and result["trial_quota"]["state"] == "fits-static-quota"
    assert result["occupancy"]["bound_blockers"] == 0
    assert result["request_headroom"]["blocked_by"] == [
        "cpu", "ephemeral-storage", "memory", "trial-namespace-live-pods"]
    assert result["request_headroom"]["resources"]["cpu"]["available"] == 5000


def test_trial_request_projection_rejects_mismatched_profile(trial, candidate):
    quota = check.inspect_trial_quota(*trial)
    candidate[2]["budgets"]["startup_seconds"] += 1
    with pytest.raises(ValueError, match="different profile"):
        check.inspect_pair(*candidate, 4096, pod_inventory=inventory(), trial_quota=quota)


def test_trial_requires_an_unscoped_one_pod_cap(trial):
    _, values, _, _ = trial
    hard = values["namespaceQuota"]
    del hard["pods"]
    assert check.inspect_trial_quota(*trial)["missing_metrics"] == ["namespaceQuota.pods"]
    hard["count/pods"] = 2
    assert check.inspect_trial_quota(*trial)["blocked_by"] == ["namespace-pod-cap-exceeds-one"]
    hard["count/pods"] = 1
    assert check.inspect_trial_quota(*trial)["state"] == "fits-static-quota"


@pytest.mark.parametrize("host", ["elsewhere", ""])
def test_trial_namespace_competitor_on_other_nodes_does_not_spend_local_requests(candidate, trial, host):
    row = cpu_pod("competitor", host=host, namespace=trial[1]["workloadNamespace"], phase="Pending")
    result = headroom(candidate, row, trial=trial)
    assert result["trial_namespace"] == {"objects": 1, "live": 1}
    assert result["blocked_by"] == ["trial-namespace-live-pods"]
    assert result["bound_pods"] == 0
    assert all(item["requested"] == 0 for item in result["resources"].values())
    assert check.inspect_trial_quota(*trial)["state"] == "fits-static-quota"


def test_retained_completed_pod_only_spends_object_count(candidate, trial):
    row = cpu_pod("retained", namespace=trial[1]["workloadNamespace"], phase="Succeeded")
    row["status"]["containerStatuses"] = [{"name": "cpu", "state": {"terminated": {"exitCode": 0}}}]
    assert headroom(candidate, row, trial=trial)["state"] == "fits-snapshot-requests"
    trial[1]["namespaceQuota"]["count/pods"] = 1
    assert headroom(candidate, row, trial=trial)["blocked_by"] == ["trial-namespace-pod-objects"]


@pytest.fixture
def pair_run(candidate):
    node, plugin, profile = candidate
    node["metadata"]["name"] = "workstation"
    trial_pod = pod("pair")
    trial_pod["metadata"]["ownerReferences"] = [{"controller": True, "kind": "Job", "uid": "trial-job"}]
    spec, status = trial_pod["spec"], trial_pod["status"]
    spec.update(restartPolicy="Never", initContainers=[{"name": "stage-inputs"}])
    status.update(initContainerStatuses=[{"name": "stage-inputs", "state": {"terminated": {"exitCode": 0}}}],
                  containerStatuses=[])
    device = "GPU-11111111-1111-2222-3333-111111111111"
    reports = {}
    for item, name, image, cpu, memory, disk, free in zip(
        spec["containers"], ("worker", "simulator"), (profile["image"], profile["topology"]["simulator_image"]),
        (4, 2), (16, 8), (6, 2), (22528, 12288),
    ):
        resources = {"cpu": str(cpu), "memory": f"{memory}Gi", "ephemeral-storage": f"{disk}Gi", check.SHARED: "1"}
        item.update(name=name, image=image, resources={"requests": resources, "limits": dict(resources)})
        status["containerStatuses"].append({
            "name": name, "imageID": "sha256:" + ("1" if name == "worker" else "2") * 64,
            "state": {"running": {}}, "restartCount": 0, "containerID": "containerd://" + name,
        })
        reports[name] = {
            "schema": "sim-platform-bootstrap.v1", "image_digest": image, "cpu_slots": cpu, "cpu_quota_slots": cpu,
            "memory_limit_mib": memory * 1024, "cuda_visible_uuids": [device],
            "ephemeral_storage_free_mib": disk * 1024, "ephemeral_storage_evidence": "filesystem_free_bytes_not_cgroup_quota",
            "gpu_devices": [{"uuid": device, "memory_total_mib": 24576, "memory_free_mib": free}],
        }
    witness = {
        "node_uid": "node-uid", "namespace": "validation", "job_uid": "trial-job", "pod_uid": "validation-pair",
        "gpu_uuid": device, "exclusive_profile_sha256": ClusterProfile.from_dict(profile).sha256,
        "evidence": {**reports["worker"], "simulator": reports["simulator"]},
    }
    active = inventory(trial_pod)
    end = deepcopy(active)
    end["metadata"]["resourceVersion"] = "v20"
    status = end["items"][0]["status"]
    status["phase"] = "Succeeded"
    status["containerStatuses"].reverse()
    for record in status["containerStatuses"]:
        record["state"] = {"terminated": {"exitCode": 0, "containerID": record["containerID"]}}
    return node, plugin, profile, 4096, witness, active, deepcopy(node), end


def test_observed_pair_exits_do_not_clear_the_device(pair_run):
    pair_run[5]["items"][0]["status"]["containerStatuses"][0]["allocatedResources"] = {"cpu": "4000m", check.SHARED: "1"}
    before = deepcopy(pair_run)
    result = audit_gpu_pair.audit(*pair_run)
    assert not result["admission"] and not result["reuse_authorized"]
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert result["same_physical_uuid_reported"] and result["reserved_margin_mib"] == 0
    assert result["min_free_minus_demand_mib"] == -4096 and pair_run == before
    assert result["runtime_image_ids"] == "stable" and result["final_node_projection"] == "matches"
    state = pair_run[-1]["items"][0]["status"]
    state["phase"] = "Failed"
    state["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 143
    assert audit_gpu_pair.audit(*pair_run)["exit_codes"] == {"worker": 0, "simulator": 143}


def test_cordon_after_trial_keeps_confirmation_of_exit_but_never_confirms_reuse(pair_run):
    pair_run[-2]["spec"] = {"unschedulable": True}
    pair_run[-1]["items"][0]["status"]["containerStatuses"][0].pop("imageID")
    result = audit_gpu_pair.audit(*pair_run)
    assert result["exit_codes"] == {"worker": 0, "simulator": 0} and not result["reuse_authorized"]
    assert result["runtime_image_ids"] == "incomplete" and "unavailable" in result["final_node_projection"]


@pytest.mark.parametrize("where, key, value", [
    ("peer", "ephemeral_storage_free_mib", None), ("peer", "ephemeral_storage_evidence", "quota"),
    ("peer", "ephemeral_storage_free_mib", 0), ("peer", "ephemeral_storage_free_mib", 2047),
    ("end", "imageID", "sha256:" + "3" * 64), ("witness", "node_uid", "different"), ("witness", "pod_uid", "different"),
    ("witness", "job_uid", "different"), ("witness", "namespace", "default"),
    ("witness", "gpu_uuid", "GPU-11111111-1111-2222-3333-111111111112"),
    ("witness", "exclusive_profile_sha256", "b" * 64), ("witness", "token", "private"),
    ("final", "uid", "new-node"), ("peer", "cpu_quota_slots", 3),
    ("peer", "image_digest", "wrong"), ("peer", "cuda_visible_uuids", []),
    ("device", "memory_free_mib", 4095), ("device", "memory_free_mib", 24577),
    ("device", "memory_total_mib", 20480), ("init", "resources", {"limits": {check.SHARED: 1}}),
    ("pod", "resourceClaims", [{"name": "other"}]), ("pod", "ephemeralContainers", [{"name": "debug"}]),
    ("limits", check.SHARED, 2), ("limits", check.GPU, 1), ("limits", "cpu", 5),
    ("start", "allocatedResources", {check.GPU: 1}), ("start", "resources", {"limits": {check.SHARED: "2"}}),
    ("pod", "resources", {"requests": {"cpu": "1"}}), ("status", "resize", "InProgress"),
    ("end", "state", {"terminated": {"exitCode": 9}}), ("start", "containerID", ""),
    ("start", "restartCount", 1), ("start", "state", {"waiting": {}}),
    ("end", "containerID", "containerd://changed"), ("end", "state", {"terminated": {"exitCode": False}}),
    ("end", "state", {"terminated": {"exitCode": 137, "reason": "ContainerStatusUnknown"}}),
    ("end", "state", {"terminated": {"exitCode": 0, "containerID": "containerd://other"}}),
    ("status", "reason", "NodeLost"), ("status", "phase", "Unknown"), ("status", "containerStatuses", []),
])
def test_trial_cannot_join_inconsistent_or_incomplete_records(pair_run, where, key, value):
    witness, first, node, last = pair_run[4:]
    start = first["items"][0]
    spec = start["spec"]
    status = last["items"][0]["status"]
    peer = witness["evidence"]["simulator"]
    fields = {
        "witness": witness, "final": node["metadata"], "peer": peer, "device": peer["gpu_devices"][0],
        "init": spec["initContainers"][0], "pod": spec, "limits": spec["containers"][0]["resources"]["limits"],
        "start": start["status"]["containerStatuses"][0], "end": status["containerStatuses"][0], "status": status,
    }
    fields[where][key] = value
    with pytest.raises(ValueError):
        audit_gpu_pair.audit(*pair_run)


@pytest.mark.parametrize("which", [5, 7])
@pytest.mark.parametrize("case", ["missing", "same-job", "namespace", "pending", "elsewhere", "other-tenant", "partial"])
def test_trial_rejects_gaps_competitors_and_replacements(pair_run, which, case):
    data = pair_run[which]
    if case == "missing":
        data["items"].clear()
    elif case == "partial":
        data["metadata"]["continue"] = "next"
    elif case == "same-job":
        sibling = deepcopy(data["items"][0])
        sibling["metadata"].update(name="sibling", uid="sibling-id")
        data["items"].append(sibling)
    else:
        other = pod("other", namespace="validation" if case in ("namespace", "elsewhere") else "other",
                    host={"pending": "", "elsewhere": "other-host"}.get(case, "workstation"))
        if case in ("namespace", "elsewhere"):
            other["spec"]["containers"] = [{"name": "cpu"}]
        data["items"].append(other)
    with pytest.raises(ValueError):
        audit_gpu_pair.audit(*pair_run)


def test_pair_audit_cli_omits_sensitive_input(pair_run, capsys, monkeypatch, tmp_path):
    args = ["audit", "--reserve-vram-mib", "4096"]
    for key, data in zip(("node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods"),
                         (*pair_run[:3], *pair_run[4:])):
        path = tmp_path / key
        path.write_text(json.dumps(data))
        args.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    audit_gpu_pair.main()
    out = capsys.readouterr().out
    assert json.loads(out)["admission"] is False
    assert pair_run[4]["gpu_uuid"] not in out and "containerd://" not in out
    path.write_text("[]")
    with pytest.raises(SystemExit):
        audit_gpu_pair.main()
    assert not capsys.readouterr().out
