"""No live device, Kubernetes credentials, database or cluster admission are used."""

from copy import deepcopy
import json
import sys

import pytest

from local_platform.cluster_execution.artifact_store.simpler_inputs import LAYOUT
from local_platform.cluster_execution.configuration import ClusterProfile
from scripts.dev import check_gpu_pair as check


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
                   "allocatable": {check.SHARED: "2", "cpu": "6000m", "memory": "24Gi", "ephemeral-storage": "8Gi"}},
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
        "pods": {"active": 1, "unconfirmed": 1, "deleting": 1, "unassigned": 1, "completed": 1},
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


@pytest.fixture
def trial(candidate):
    values = {
        "workloadNamespace": "test-trial", "clusterConfiguration": {"namespace": "test-trial"},
        "namespaceQuota": {"requests." + check.GPU: 0, "requests." + check.SHARED: "2",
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


def test_trial_cli_requires_all_evidence_together(candidate, trial, tmp_path, monkeypatch, capsys):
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
