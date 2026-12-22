"""Inspect an offline two-container time-slicing proposal. Never admit or dispatch work."""

import argparse
import json
from collections import Counter
from math import ceil
from pathlib import Path

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.gpu_placement import allocatable_gpus, exclusive_gpu_slots
from local_platform.cluster_execution.models import dns_label, resource_quantity
from local_platform.cluster_execution.profile_v2 import peer_role
from scripts.dev.cluster_quota import input_storage, node_pod_capacity, pod_demand, quota_limit


GPU = "nvidia.com/gpu"
SHARED = GPU + ".shared"
MODE = "execution.sim-platform.io/gpu-sharing"
METRICS = {"cpu": 1000, "memory": 1, "ephemeral-storage": 1}


def profile_digest_key(shared):
    return "shared_profile_sha256" if shared else "exclusive_profile_sha256"


def node_name(metadata):
    name = metadata["name"]
    if not isinstance(name, str) or len(name) > 253:
        raise ValueError("Invalid node name")
    for part in name.split("."):
        dns_label(part, "node name")
    return name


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
    uid = metadata.get("uid")
    if (node["kind"] != "Node" or not isinstance(uid, str) or not uid.strip() or metadata.get("deletionTimestamp")
            or spec.get("unschedulable")
            or [c["status"] for c in status["conditions"] if c["type"] == "Ready"] != ["True"]):
        raise ValueError("Expected one schedulable Ready node snapshot")

    # Only a projection can substitute the exclusive pool selector. A real
    # shared profile must also pass the same inventory check used at startup.
    if profile.gpu_class.paired_time_slicing:
        if node.get("apiVersion") != "v1" or allocatable_gpus(node, profile.gpu_class) != 1:
            raise ValueError("Expected a v1 Node with the frozen pair's two allocatable replicas")
        node_name(metadata)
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
    demand = pod_demand(profile.resources, False, whole=0, shared=2)
    for key in METRICS:
        if resource_quantity(allocatable[key]) < demand[key]:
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


def pod_exit_evidence(pod):
    """Separate the declared device requests and recorded exits from pending garbage collection."""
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
    return requested, finished


def pod_state(pod):
    """A deleting Pod remains a blocker even when all containers have stopped."""
    requested, finished = pod_exit_evidence(pod)
    if pod["metadata"].get("deletionTimestamp"):
        return requested, "deleting"
    if finished:
        return requested, "completed"
    phase = pod.get("status", {}).get("phase")
    return requested, "unconfirmed" if phase in {"Failed", "Succeeded", "Unknown"} else "active"


def _pod_requests(pod):
    """Componentwise requests booked on this node. Unknown shapes never signal a fit."""
    spec, status = pod["spec"], pod.get("status", {})
    # Pod-level budgets, in-place resize and unexpected debug requests need scheduler evidence.
    if (spec.get("resources") or status.get("resize") or status.get("allocatedResources")
            or any(c.get("type") in {"PodResizePending", "PodResizeInProgress"} and c.get("status") == "True"
                   for c in status.get("conditions", []))
            or any(item.get("resources") for item in spec.get("ephemeralContainers", []))):
        return None
    running, peak = Counter(), Counter()
    for group, records in (("initContainers", "initContainerStatuses"), ("containers", "containerStatuses")):
        actual = {s["name"]: s for s in status.get(records, [])}
        if len(actual) != len(status.get(records, [])):
            return None
        for item in spec.get(group, []):
            resources = item.get("resources", {})
            declared = resources.get("requests", {})
            limits = resources.get("limits", {})
            request = Counter({k: resource_quantity(declared.get(k, limits.get(k, 0))) for k in METRICS})
            observed = actual.pop(item["name"], {})
            for amounts in (observed.get("allocatedResources", {}), observed.get("resources", {}).get("requests", {})):
                if any(k in amounts and resource_quantity(amounts[k]) != request[k] for k in METRICS):
                    return None
            if group == "initContainers":
                # Restartable init containers stay resident for later init stages and regular containers.
                peak |= running + request
                if "restartPolicy" not in item:
                    continue
                if item["restartPolicy"] != "Always":
                    return None
            running += request
        if actual:
            return None
    total = (running | peak) + Counter({k: resource_quantity(spec.get("overhead", {}).get(k, 0)) for k in METRICS})
    return {key: ceil(total[key] * scale) for key, scale in METRICS.items()}


class _RequestBalance:
    """A single PodList pass, with separate node and trial-namespace accounting."""

    def __init__(self, trial):
        self.namespace = trial["namespace"] if trial else None
        self.limits = trial["namespace_pod_limits"] if trial else {}
        self.objects = self.live = self.bound = self.unassigned = 0
        self.used = Counter()
        self.unknown = set()

    def observe(self, pod, placement, host, state):
        if pod["metadata"]["namespace"] == self.namespace:
            self.objects += 1
            self.live += state != "completed"
        if not placement and state != "completed":
            self.unassigned += 1
        if placement != host or state == "completed":
            return
        self.bound += 1
        try:
            request = _pod_requests(pod)
        except ValueError:
            request = None
        if request is None:
            self.unknown.add("unresolved-bound-requests")
        else:
            self.used.update(request)
        if state == "unconfirmed":
            self.unknown.add("unconfirmed-pod-exit")

    def report(self, node, profile, occupancy, *, runtime_verified):
        if occupancy["state"] == "not-checked":
            return {"state": "unknown", "admission": False, "unknown": ["pod-inventory"]}
        blocked = set()
        if occupancy["bound_blockers"]:
            blocked.add("bound-device-requests")
        if occupancy["pods"]["unassigned"]:
            self.unknown.add("unassigned-device-requests")
        if profile.policy["placement"].get("runtimeClassName") and not runtime_verified:
            self.unknown.add("trial-runtime-overhead")
        if self.live:
            blocked.add("trial-namespace-live-pods")
        if "count/pods" in self.limits and self.objects + 1 > self.limits["count/pods"]:
            blocked.add("trial-namespace-pod-objects")
        demand = pod_demand(profile.resources, False, whole=0, shared=2)
        # Node pod slots are independent of the trial namespace quota and of CPU requests.
        slots = node_pod_capacity(node["status"]["allocatable"])
        if slots is None:
            self.unknown.add("node-pod-capacity")
        elif self.bound + 1 > slots:
            blocked.add("node-pod-capacity")
        values = {}
        known = "unresolved-bound-requests" not in self.unknown
        projected = known and "trial-runtime-overhead" not in self.unknown
        for key, scale in METRICS.items():
            allocatable = int(resource_quantity(node["status"]["allocatable"][key]) * scale)
            required = demand[key] * scale
            if self.used[key] + required > allocatable:
                blocked.add(key)
            available = allocatable - self.used[key] if known else None
            values[key] = {
                "unit": "millicores" if key == "cpu" else "bytes", "allocatable": allocatable,
                "requested": self.used[key] if known else None, "available": available, "trial": required,
                "remaining_after_trial": available - required if projected else None,
            }
        return {"admission": False, "blocked_by": sorted(blocked), "unknown": sorted(self.unknown),
                "state": "blocked" if blocked else "unknown" if self.unknown else "fits-snapshot-requests",
                "allocatable_pods": slots, "bound_pods": self.bound, "unassigned_pods": self.unassigned, "resources": values,
                "trial_namespace": {"objects": self.objects, "live": self.live} if self.namespace else None}


def _pending_exclusive_pool(node, pod):
    """A still-unbound whole-GPU Pod with a hard selector excluding this trial node."""
    spec, status = pod["spec"], pod.get("status", {})
    if (node["metadata"].get("labels", {}).get(MODE) != "paired-time-slicing"
            or spec.get("nodeSelector", {}).get(MODE) != "exclusive"
            or spec.get("schedulerName", "default-scheduler") != "default-scheduler"
            or status.get("phase") != "Pending" or set(status) - {"phase", "conditions", "qosClass"}
            or any(c.get("type") != "PodScheduled" or c.get("status") != "False"
                   for c in status.get("conditions", []))
            or spec.get("resourceClaims") or spec.get("resources") or spec.get("ephemeralContainers")
            or set(spec.get("overhead", {})) - METRICS.keys()):
        return False
    # Do not infer placement from a product name or disregard a mixed/unknown device request.
    whole = False
    for group in ("initContainers", "containers"):
        for container in spec.get(group, []):
            resources = container.get("resources", {})
            requests, limits = resources.get("requests", {}), resources.get("limits", {})
            if (set(resources) - {"requests", "limits"}
                    or (requests.keys() | limits.keys()) - METRICS.keys() - {GPU}):
                return False
            count = resource_quantity(limits.get(GPU, 0))
            if count != int(count) or resource_quantity(requests.get(GPU, count)) != count:
                return False
            whole |= count > 0
    return whole


def inspect_pods(node, pods, *, balance=None):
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
    counts = dict(active=0, deleting=0, unconfirmed=0, completed=0, unassigned=0, pending_exclusive_pool=0)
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
        elsewhere = bool(placement) and placement != host
        if elsewhere and (balance is None or key[0] != balance.namespace):
            continue
        requested, state = pod_state(pod)
        if balance is not None:
            balance.observe(pod, placement, host, state)
        if not requested or elsewhere:
            continue
        if placement:
            counts[state] += 1
        elif state == "active" and _pending_exclusive_pool(node, pod):
            counts["pending_exclusive_pool"] += 1
        elif state != "completed":
            counts["unassigned"] += 1
    occupied = counts["active"] + counts["deleting"] + counts["unconfirmed"]
    return {"state": "device-requests-observed" if occupied else "no-bound-device-requests-observed",
            "pod_list_version": revision, "bound_blockers": occupied, "pods": counts}


def _runtime(profile, pair):
    """Only measured, placement-neutral runtime classes can be projected without changing the budget."""
    from scripts.dev.build_staged_image import pinned

    record = pinned(*pair)
    meta = record.get("metadata") if isinstance(record, dict) else None
    name = profile.policy["placement"].get("runtimeClassName")
    if (not name or not isinstance(meta, dict) or meta.get("name") != name
            or any(not isinstance(meta.get(key), str) or not meta[key].strip() for key in ("uid", "resourceVersion"))
            or meta.get("namespace") or meta.get("deletionTimestamp")
            or record.get("apiVersion") != "node.k8s.io/v1" or record.get("kind") != "RuntimeClass"
            or record.get("overhead") not in (None, {}) or record.get("scheduling") not in (None, {})):
        raise ValueError("Expected the named RuntimeClass without extra scheduling or overhead")
    dns_label(record.get("handler"), "RuntimeClass handler")


def inspect_pair(node, plugin, document, reserve_vram_mib, *, pod_inventory=None, trial_quota=None, runtime_class=None,
                 shared=False):
    """Keep exclusive projections separate from checks of a frozen shared request."""
    profile = ClusterProfile.from_dict(document)
    if bool(profile.gpu_class and profile.gpu_class.paired_time_slicing) != shared:
        raise ValueError("The frozen GPU mode differs from the requested check")
    if shared and profile.gpu_class.reserve_mib != reserve_vram_mib:
        raise ValueError("The trial reserve differs from the shared profile")
    budget = profile.paired_vram(reserve_vram_mib)
    role = peer_role(profile.policy["topology"])
    check_plugin(plugin)
    memory = check_node(node, profile)
    if runtime_class is not None:
        _runtime(profile, runtime_class)
    binding = profile_digest_key(shared)
    if trial_quota is not None and trial_quota.get(binding) != profile.sha256:
        raise ValueError("Trial quota projection belongs to a different profile")
    balance = _RequestBalance(trial_quota)
    occupancy = inspect_pods(node, pod_inventory, balance=balance)
    return {
        "check": "offline-capacity-only" if pod_inventory is None else "offline-capacity-and-pod-requests",
        "occupancy": occupancy,
        "request_headroom": balance.report(node, profile, occupancy, runtime_verified=runtime_class is not None),
        **({"runtime_class_sha256": runtime_class[1]} if runtime_class is not None else {}),
        "admission": False,
        "node_uid": node["metadata"]["uid"],
        "profile": profile.id,
        binding: profile.sha256,
        "shared_resource": SHARED,
        "replicas_per_container": {"primary": 1, role: 1},
        "vram_mib": {"physical": memory, **budget},
    }


def inspect_trial_quota(document, values, priority_class, protected_namespaces):
    """Compare one projected Pod with trial quotas without admitting or modifying a profile."""
    return trial_quota_and_site(document, values, priority_class, protected_namespaces)[0]


def trial_quota_and_site(document, values, priority_class, protected_namespaces, *, shared=False):
    """Keep the validated replica configuration private to the offline business renderer."""
    profile = ClusterProfile.from_dict(document)
    if shared:
        if not profile.gpu_class or not profile.gpu_class.paired_time_slicing:
            raise ValueError("Expected the frozen shared profile")
    elif exclusive_gpu_slots(profile) != 2:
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
    storage, site = input_storage(config, (profile,))
    if site is None and "profiles" in config:
        configured = config["profiles"]
        if not isinstance(configured, list):
            raise ValueError("Expected a list of trial profiles")
        profiles = [ClusterProfile.from_dict(row) for row in configured]
        by_id = {row.id: row.sha256 for row in profiles}
        if len(profiles) != len(by_id) or by_id.get(profile.id) != profile.sha256:
            raise ValueError("Trial configuration does not uniquely identify the frozen pair")
    if profile.id in storage:
        if not isinstance(storage[profile.id], str) or len(storage[profile.id]) > 253:
            raise ValueError("Invalid storage class")
        for part in storage[profile.id].split("."):
            dns_label(part, "storage class")
    claim = storage.get(profile.id)
    demand = pod_demand(profile.resources, bool(claim), whole=0, shared=2)
    device_keys = {"requests." + GPU, "requests." + SHARED}
    missing = {"cpu", "memory", "ephemeral-storage", *device_keys}
    pod_limits = {}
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
            missing.discard(metric)
            if group == "namespaceQuota" and metric in {"pods", "count/pods"}:
                pod_limits[metric] = int(amount)
            # No partial trial or additional device claim in the isolated namespace.
            if amount < demand[metric] or (metric in device_keys and amount != demand[metric]):
                blocked.add(group + "." + key)
    # A PriorityClass-scoped quota cannot isolate the namespace from other Pods.
    if not pod_limits:
        missing.add("namespaceQuota.pods")
    elif min(pod_limits.values()) > 1:
        blocked.add("namespace-pod-cap-exceeds-one")
    return {
        "check": "offline-trial-quota-only", "admission": False,
        "namespace_pod_limits": pod_limits,
        "state": "blocked" if blocked else "insufficient-evidence" if missing else "fits-static-quota",
        "blocked_by": sorted(blocked), "missing_metrics": sorted(missing),
        "profile": profile.id, profile_digest_key(shared): profile.sha256,
        "namespace": namespace, "priority_class": priority,
        "pods": 1, "shared_resource": SHARED, "replicas_per_container": {"primary": 1, role: 1},
    }, site


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True, help="Single Kubernetes Node JSON snapshot")
    parser.add_argument("--plugin", type=Path, required=True, help="NVIDIA device plugin v1 JSON configuration")
    parser.add_argument("--profile", type=Path, required=True, help="Existing exclusive paired profile v2 JSON")
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    parser.add_argument("--pod-inventory", type=Path, help="Optional complete v1 PodList from all namespaces")
    parser.add_argument("--trial-values", type=Path, help="Chart JSON with the isolated namespace and quota maps")
    parser.add_argument("--runtime-class", nargs=2, metavar=("FILE", "SHA256"))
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
        trial = None
        if args.trial_values:
            trial = inspect_trial_quota(
                profile, json.loads(args.trial_values.read_bytes()), json.loads(args.priority_class.read_bytes()),
                args.protect_namespace,
            )
        report = inspect_pair(node, plugin, profile, args.reserve_vram_mib, pod_inventory=pods, trial_quota=trial,
                              runtime_class=args.runtime_class)
        if trial is not None:
            report["trial_quota"] = trial
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
