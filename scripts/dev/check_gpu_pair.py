"""Inspect an offline two-container time-slicing proposal. Never admit or dispatch work."""

import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.gpu_placement import exclusive_gpu_slots
from local_platform.cluster_execution.models import dns_label, resource_quantity
from local_platform.cluster_execution.profile_v2 import container_resources, peer_role
from scripts.dev.cluster_quota import pod_demand, quota_limit


GPU = "nvidia.com/gpu"
SHARED = GPU + ".shared"
MODE = "execution.sim-platform.io/gpu-sharing"


def check_plugin(plugin):
    sharing = plugin.get("sharing", {})
    policy = sharing.get("timeSlicing", {})
    entries = policy.get("resources")
    if (
        plugin.get("version") != "v1"
        or plugin.get("flags", {}).get("migStrategy", "none") != "none"
        or plugin.get("resources")
        or set(sharing) != {"timeSlicing"}
        or policy.get("renameByDefault") is not True
        or policy.get("failRequestsGreaterThanOne") is not True
        or entries != [{"name": GPU, "replicas": 2}]
        or type(entries[0]["replicas"]) is not int
    ):
        raise ValueError("Use time-slicing only, two renamed replicas and one request per container")


def check_node(node, profile):
    metadata, status, spec = node["metadata"], node["status"], node.get("spec", {})
    labels = metadata["labels"]
    if (node["kind"] != "Node" or not metadata.get("uid") or metadata.get("deletionTimestamp")
            or spec.get("unschedulable")
            or [c["status"] for c in status["conditions"] if c["type"] == "Ready"] != ["True"]):
        raise ValueError("Expected one schedulable Ready node snapshot")

    # Compare an existing exclusive profile's demand with the proposed pool.
    # Its scheduler selector still requires exclusive GPUs and is never changed.
    placement = profile.policy["placement"]
    if placement.get("affinity") or any(t["effect"] in {"NoSchedule", "NoExecute"} for t in spec.get("taints", [])):
        raise ValueError("Offline projection requires simple placement on an untainted node")
    expected = {
        MODE: "paired-time-slicing",
        GPU + ".count": "1",
        GPU + ".replicas": "2",
        GPU + ".sharing-strategy": "time-slicing",
    }
    selectors = profile.gpu_class.node_selector
    if (any(labels.get(key) != value for key, value in selectors.items() if key != MODE)
            or any(labels.get(key) != value for key, value in expected.items())
            or labels.get("nvidia.com/mig.strategy") not in (None, "none")):
        raise ValueError("Expected a dedicated one-card time-slicing pool matching the GPU product")
    for field in ("capacity", "allocatable"):
        reported = status[field]
        if (reported.get(SHARED) != "2" or reported.get(GPU, "0") != "0"
                or any(name.startswith("nvidia.com/mig-") and value != "0" for name, value in reported.items())):
            raise ValueError("Require exactly two shared units and no whole or MIG devices")
    allocatable = status["allocatable"]
    for key, demand in (("cpu", profile.resources.cpu_slots), ("memory", profile.resources.memory_mib * 2**20),
                        ("ephemeral-storage", profile.resources.ephemeral_storage_mib * 2**20)):
        if resource_quantity(allocatable[key]) < demand:
            raise ValueError("Paired demand exceeds total allocatable " + key)
    memory = labels[GPU + ".memory"]
    if (not isinstance(memory, str) or not memory.isascii() or not memory.isdecimal()
            or int(memory) < profile.gpu_class.memory_mib):
        raise ValueError("Physical VRAM is missing or smaller than the trusted GPU class")
    return int(memory)


def device_resource(key):
    return key in {GPU, SHARED} or key.startswith("nvidia.com/mig-")


def has_device(mapping):
    if not isinstance(mapping, dict):
        raise ValueError("Expected a Pod resource map")
    return any(device_resource(k) and resource_quantity(v) != 0 for k, v in mapping.items())


def claims_devices(resources):
    if not isinstance(resources, dict):
        raise ValueError("Expected Pod or container resource requirements")
    return (bool(resources.get("claims")) or has_device(resources.get("requests", {}))
            or has_device(resources.get("limits", {})))


def pod_device_state(pod):
    """Conservatively count declared device use, including init, restart and resize state."""
    spec = pod["spec"]
    status = pod.get("status", {})
    requested = (bool(spec.get("resourceClaims") or status.get("resourceClaimStatuses"))
                 or claims_devices(spec.get("resources", {})) or has_device(spec.get("overhead", {})))
    finished = (status.get("phase") in {"Succeeded", "Failed"}
                and status.get("reason") not in {"NodeLost", "ContainerStatusUnknown"})
    if not spec.get("containers"):
        raise ValueError("Incomplete Pod container inventory")
    for group, records in (("initContainers", "initContainerStatuses"), ("containers", "containerStatuses"),
                           ("ephemeralContainers", "ephemeralContainerStatuses")):
        targets = spec.get(group, [])
        actual = status.get(records, [])
        names = {container["name"] for container in targets}
        if len(names) != len(targets) or not all(names):
            raise ValueError("Incomplete or duplicate Pod container names")
        if len(actual) != len(names) or {item["name"] for item in actual} != names:
            finished = False
        for item in targets:
            requested |= claims_devices(item.get("resources", {}))
        for item in actual:
            requested |= has_device(item.get("allocatedResources", {})) or claims_devices(item.get("resources", {}))
            state = item.get("state", {})
            exit_state = state.get("terminated", {})
            if (set(state) != {"terminated"} or type(exit_state.get("exitCode")) is not int
                    or exit_state.get("reason") in {"NodeLost", "ContainerStatusUnknown"}):
                finished = False
    if not requested:
        return None
    if pod["metadata"].get("deletionTimestamp"):
        return "deleting"
    if finished:
        return "completed"
    return "unconfirmed" if status.get("phase") in {"Failed", "Succeeded", "Unknown"} else "active"


def inspect_pods(node, pods):
    """Use one whole all-namespace snapshot. It cannot prove availability or reserve a device."""
    if pods is None:
        return {"state": "not-checked"}
    host = node["metadata"].get("name")
    meta = pods.get("metadata", {})
    revision = meta.get("resourceVersion")
    if (not isinstance(host, str) or not host or pods.get("kind") != "PodList" or pods.get("apiVersion") != "v1"
            or not isinstance(pods.get("items"), list) or not isinstance(revision, str) or not revision
            or meta.get("namespace") or meta.get("continue") or meta.get("remainingItemCount", 0)):
        raise ValueError("Expected a named node and a complete all-namespace v1 PodList with resourceVersion")
    counts = dict(active=0, deleting=0, unconfirmed=0, completed=0, unassigned=0)
    uids, names = set(), set()
    for pod in pods["items"]:
        identity = pod.get("metadata", {})
        uid = identity.get("uid")
        key = identity.get("namespace"), identity.get("name")
        if (pod.get("kind", "Pod") != "Pod" or not uid or not all(key) or uid in uids or key in names):
            raise ValueError("Incomplete or duplicate Pod identity")
        uids.add(uid)
        names.add(key)
        placement = pod["spec"].get("nodeName", "")
        if not isinstance(placement, str):
            raise ValueError("Invalid Pod placement")
        if placement and placement != host:
            continue
        state = pod_device_state(pod)
        if not state:
            continue
        if placement:
            counts[state] += 1
        elif state != "completed":
            counts["unassigned"] += 1
    occupied = counts["active"] + counts["deleting"] + counts["unconfirmed"]
    return {"state": "device-requests-observed" if occupied else "no-bound-device-requests-observed",
            "pod_list_version": revision, "bound_blockers": occupied, "pods": counts}


def inspect_pair(node, plugin, document, reserve_vram_mib, *, pod_inventory=None):
    """Project only dual-GPU profiles. A single GPU consumer would leave a replica free."""
    profile = ClusterProfile.from_dict(document)
    topology = (profile.policy or {}).get("topology")
    if not isinstance(topology, dict):
        raise ValueError("Expected a paired v2 profile with two GPU consumers")
    primary = container_resources(profile.resources.to_dict(), topology)["gpu_memory_mib"]
    role = peer_role(topology)
    other = topology[role + "_resources"]["gpu_memory_mib"]
    if not primary or not other:
        raise ValueError("Single GPU consumers must stay on an exclusive pool")
    if type(reserve_vram_mib) is not int or reserve_vram_mib <= 0:
        raise ValueError("Provide a positive VRAM reserve in MiB")
    check_plugin(plugin)
    memory = check_node(node, profile)
    budget = min(memory, profile.gpu_class.memory_mib)
    remainder = budget - primary - other - reserve_vram_mib
    if remainder < 0:
        raise ValueError(f"Combined VRAM demand with reserve exceeds the class budget by {-remainder} MiB")
    return {
        "check": "offline-capacity-only" if pod_inventory is None else "offline-capacity-and-pod-requests",
        "occupancy": inspect_pods(node, pod_inventory),
        "admission": False,
        "node_uid": node["metadata"]["uid"],
        "profile": profile.id,
        "exclusive_profile_sha256": profile.sha256,
        "shared_resource": SHARED,
        "replicas_per_container": {"primary": 1, role: 1},
        "vram_mib": {"physical": memory, "budget": budget, "primary": primary, role: other,
                     "reserve": reserve_vram_mib, "remaining": remainder},
    }


def inspect_trial_quota(document, values, priority_class, protected_namespaces):
    """Compare one projected Pod with trial quotas without admitting or modifying a profile."""
    profile = ClusterProfile.from_dict(document)
    if exclusive_gpu_slots(profile) != 2:
        raise ValueError("Only paired v2 profiles with two GPU consumers can be projected")
    role = peer_role(profile.policy["topology"])
    priority = profile.policy["placement"].get("priorityClassName")
    if not priority or not isinstance(values, dict) or not isinstance(priority_class, dict):
        raise ValueError("Supply a named priority, Chart quota values and a PriorityClass document")
    if not isinstance(protected_namespaces, list) or not protected_namespaces:
        raise ValueError("Supply the protected site namespaces")
    protected = {dns_label(name) for name in protected_namespaces}
    namespace = dns_label(values.get("workloadNamespace"), "trial workload namespace")
    config = values.get("clusterConfiguration")
    if not isinstance(config, dict) or config.get("namespace") != namespace:
        raise ValueError("The Chart and cluster configuration must name the same explicit namespace")
    storage = config.get("input_storage_classes", {})
    if not isinstance(storage, dict):
        raise ValueError("Expected a mapping of input storage classes")
    if profile.id in storage:
        if not isinstance(storage[profile.id], str) or len(storage[profile.id]) > 253:
            raise ValueError("Invalid storage class")
        for part in storage[profile.id].split("."):
            dns_label(part, "storage class")
    claim = storage.get(profile.id)
    demand = pod_demand(profile.resources, bool(claim), whole=0, shared=2)
    device_keys = {"requests." + GPU, "requests." + SHARED}
    missing = {"cpu", "memory", "ephemeral-storage", "pods", *device_keys}
    if claim:
        missing.update({"requests.storage", "persistentvolumeclaims"})
    blocked = set()
    if namespace in protected:
        blocked.add("protected-namespace")
    meta = priority_class.get("metadata")
    if (priority_class.get("apiVersion") != "scheduling.k8s.io/v1"
            or priority_class.get("kind") != "PriorityClass" or not isinstance(meta, dict)
            or meta.get("name") != priority or meta.get("deletionTimestamp") or meta.get("namespace")
            or type(priority_class.get("value")) is not int or not -(2**31) <= priority_class["value"] <= 10**9
            or priority_class.get("preemptionPolicy") != "Never"
            or priority_class.get("globalDefault", False) is not False):
        blocked.add("priority-class")
    worker = values.get("workerQuota")
    if not isinstance(worker, dict) or set(worker) != {"hard", "priorityClasses"}:
        raise ValueError("Supply workerQuota.hard and workerQuota.priorityClasses")
    classes = worker["priorityClasses"]
    if not isinstance(classes, list) or not all(isinstance(c, str) and c.strip() for c in classes):
        raise ValueError("Invalid workerQuota.priorityClasses")
    if priority not in classes:
        blocked.add("unmatched-worker-priority")
    for group, hard in (("namespaceQuota", values.get("namespaceQuota")), ("workerQuota.hard", worker["hard"])):
        if not isinstance(hard, dict) or not hard:
            raise ValueError("Supply a nonempty flat map for " + group)
        for key, raw in hard.items():
            metric, storage_class, amount = quota_limit(group, key, raw)
            if (group == "workerQuota.hard" and priority not in classes) or storage_class not in (None, claim):
                continue
            missing.discard("pods" if metric == "count/pods" else metric)
            # No partial trial or additional device claim in the isolated namespace.
            if amount < demand[metric] or (metric in device_keys and amount != demand[metric]):
                blocked.add(group + "." + key)
    return {
        "check": "offline-trial-quota-only", "admission": False,
        "state": "blocked" if blocked else "insufficient-evidence" if missing else "fits-static-quota",
        "blocked_by": sorted(blocked), "missing_metrics": sorted(missing),
        "profile": profile.id, "exclusive_profile_sha256": profile.sha256,
        "namespace": namespace, "priority_class": priority,
        "pods": 1, "shared_resource": SHARED, "replicas_per_container": {"primary": 1, role: 1},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True, help="Single Kubernetes Node JSON snapshot")
    parser.add_argument("--plugin", type=Path, required=True, help="NVIDIA device plugin v1 JSON configuration")
    parser.add_argument("--profile", type=Path, required=True, help="Existing exclusive paired profile v2 JSON")
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    parser.add_argument("--pod-inventory", type=Path, help="Optional complete v1 PodList from all namespaces")
    parser.add_argument("--trial-values", type=Path, help="Chart JSON with the isolated namespace and quota maps")
    parser.add_argument("--priority-class", type=Path, help="Worker PriorityClass JSON for the trial")
    parser.add_argument("--protect-namespace", action="append", help="Existing namespace to exclude, repeat as needed")
    args = parser.parse_args()
    evidence = (args.trial_values, args.priority_class, args.protect_namespace)
    if any(evidence) and not all(evidence):
        parser.error("Supply --trial-values, --priority-class and --protect-namespace together")
    try:
        node, plugin, profile = (json.loads(path.read_bytes()) for path in (args.node, args.plugin, args.profile))
        pods = json.loads(args.pod_inventory.read_bytes()) if args.pod_inventory else None
        if args.pod_inventory and not isinstance(pods, dict):
            raise ValueError("Expected a v1 PodList document")
        report = inspect_pair(node, plugin, profile, args.reserve_vram_mib, pod_inventory=pods)
        if args.trial_values:
            report["trial_quota"] = inspect_trial_quota(
                profile, json.loads(args.trial_values.read_bytes()), json.loads(args.priority_class.read_bytes()),
                args.protect_namespace,
            )
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
