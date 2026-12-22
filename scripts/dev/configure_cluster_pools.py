"""Size PostgreSQL dispatch lanes from a dedicated K8s pool and operator reserves."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import subprocess

from local_platform.cluster_execution.configuration import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.gpu_placement import (
    allocatable_gpus, exclusive_gpu_slots, gpu_node_digest, node_ready, physical_gpu_slots, validate_gpu_node_binding,
)
from local_platform.cluster_execution.models import resource_quantity
from local_platform.cluster_execution.profile_v2 import REQUIRED
from local_platform.persistence.postgres import connect, require_schema
from scripts.dev.cluster_quota import input_storage, node_pod_capacity, pod_demand, quota_limit


def selector_matches(term, labels):
    value = labels.get(term["key"])
    op, values = term["operator"], term.get("values", [])
    if op == "In":
        return value in values
    if op == "NotIn":
        return value not in values
    if op == "Exists":
        return value is not None
    if op == "DoesNotExist":
        return value is None
    try:
        number, bound = int(value), int(values[0])
    except (ValueError, TypeError):
        return False
    return number > bound if op == "Gt" else number < bound


def eligible_for(node, profile):
    labels = node["metadata"].get("labels", {})
    placement = profile.policy["placement"] if profile.policy else {}
    selectors = {**(profile.gpu_class.node_selector if profile.gpu_class else {}), **placement.get("nodeSelector", {})}
    if any(labels.get(k) != v for k, v in selectors.items()):
        return False
    affinity = placement.get("affinity", {})
    if any(REQUIRED in affinity.get(k, {}) for k in ("podAffinity", "podAntiAffinity")):
        raise ValueError("Sizing this profile requires a Pod topology inventory")
    required = affinity.get("nodeAffinity", {}).get(REQUIRED, {}).get("nodeSelectorTerms", [])
    fields = {"metadata.name": node["metadata"]["name"]}
    if required and not any(
        all(selector_matches(e, labels) for e in t.get("matchExpressions", []))
        and all(selector_matches(e, fields) for e in t.get("matchFields", []))
        for t in required
    ):
        return False
    for taint in node.get("spec", {}).get("taints", []):
        if taint["effect"] not in {"NoSchedule", "NoExecute"}:
            continue
        if not any(
            (not tol.get("effect") or tol["effect"] == taint["effect"])
            and (not tol.get("key") or tol["key"] == taint["key"])
            and (tol.get("operator", "Equal") == "Exists" or tol.get("value", "") == taint.get("value", ""))
            for tol in placement.get("tolerations", [])
        ):
            return False
    return True


def quota_bounds(values, profiles, storage, *, gpu_ids=None, serial_gpu=False):
    """Bound the worst set of runnable profiles in each quota, once across all nodes."""
    worker = values.get("workerQuota", {})
    if not isinstance(worker, dict) or set(worker) - {"hard", "priorityClasses"}:
        raise ValueError("Expected workerQuota.priorityClasses and workerQuota.hard")
    classes = worker.get("priorityClasses", [])
    if (not isinstance(classes, list) or not all(isinstance(v, str) and v for v in classes)
            or (worker.get("hard") and not classes)):
        raise ValueError("Set workerQuota.priorityClasses before using a scoped quota")
    matched = [p for p in profiles if (p.policy or {}).get("placement", {}).get("priorityClassName") in classes]
    if worker.get("hard") and not matched:
        raise ValueError("No worker profile belongs to the configured quota PriorityClasses")
    bounds = []
    for group, hard, selected in (
        ("workerQuota.hard", worker.get("hard", {}), matched),
        ("namespaceQuota", values.get("namespaceQuota", {}), profiles),
    ):
        if not isinstance(hard, dict) or "hard" in hard:
            raise ValueError(f"Expected a flat quota map for {group}")
        for key, quantity in sorted(hard.items()):
            name, storage_class, total = quota_limit(group, key, quantity)
            costs = {"cpu": Decimal(0), "gpu": Decimal(0)}
            for profile in selected:
                if profile.gpu_class and gpu_ids is not None and profile.id not in gpu_ids:
                    continue
                request = profile.resources
                units = physical_gpu_slots(profile)
                lane = "gpu" if units else "cpu"
                claim = profile.id in storage and storage_class in (None, storage[profile.id])
                whole = exclusive_gpu_slots(profile)
                amount = pod_demand(request, claim, whole=whole, shared=2 if units and not whole else 0)[name]
                denominator = 1 if serial_gpu else max(1, units)
                costs[lane] = max(costs[lane], Decimal(amount) / denominator)
            bounds.append((group, key, total, costs))
    return bounds


def bounded(slots, bounds, lane, other):
    opposite = "gpu" if lane == "cpu" else "cpu"
    for _, _, total, cost in bounds:
        if cost[lane]:
            allowed = int(max(0, total - other * cost[opposite]) // cost[lane])
            slots = min(slots, allowed) if slots is not None else allowed
    return slots


def job_cost(profile):
    request = profile.resources
    return request.cpu_slots, request.memory_mib, request.ephemeral_storage_mib, 1


def node_budget(node, reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib, reserve_pods):
    allocated = node["status"]["allocatable"]
    pods = node_pod_capacity(allocated)
    if pods is None:
        raise ValueError(f"Missing allocatable.pods for node {node['metadata']['name']}")
    return (
        max(0, resource_quantity(allocated["cpu"]) - reserve_cpu),
        max(0, int(resource_quantity(allocated["memory"]) // 2**20) - reserve_memory_mib),
        max(0, int(resource_quantity(allocated.get("ephemeral-storage", "0")) // 2**20) - reserve_ephemeral_mib),
        max(0, pods - reserve_pods),
    )


def gpu_candidates(nodes, profiles, values, storage, max_gpu_slots, keep_cpu):
    """Check whole jobs on one node before pooling device slots across profiles."""
    eligible = set()
    results = {}
    for profile in profiles:
        if profile.gpu_class is None:
            continue
        slots = physical_gpu_slots(profile)
        name = profile.id
        limit = bounded(max_gpu_slots, quota_bounds(values, profiles, storage, gpu_ids={name}), "gpu", keep_cpu)
        result = results[name] = {
            "profile_sha256": profile.sha256, "required_slots": slots, "fitting_nodes": [], "blocked_by": None,
        }
        if profile.gpu_class.paired_time_slicing:
            result["shared_units"] = 2
            result["vram_mib"] = profile.paired_vram(profile.gpu_class.reserve_mib)
        if limit is not None and slots > limit:
            result["blocked_by"] = "site-or-quota-limit"
            continue
        needed = job_cost(profile)
        reason = "no-matching-ready-node"
        for node, _, candidates, available, cpu_job in nodes:
            if name not in candidates:
                continue
            reason = "no-fitting-node"
            if (allocatable_gpus(node, profile.gpu_class) >= slots
                    and all(total - reserved >= demand for total, reserved, demand in zip(available, cpu_job, needed))):
                result["fitting_nodes"].append(node["metadata"]["name"])
        if result["fitting_nodes"]:
            result["fitting_nodes"].sort()
            eligible.add(name)
        else:
            result["blocked_by"] = reason
    return results, eligible


def node_gpu_reservation(profiles, devices, available):
    """Bound a whole number of one- and two-device jobs, without rounding per device."""
    singles, pairs = [0] * len(available), [0] * len(available)
    for profile in profiles:
        size = physical_gpu_slots(profile)
        if size not in (1, 2):
            raise ValueError("Expected one or two whole devices per GPU Pod")
        cost = singles if size == 1 else pairs
        for i, quantity in enumerate(job_cost(profile)):
            cost[i] = max(cost[i], quantity)

    def peak(slots):
        # For each resource the worst mix is all singles, or as many pairs
        # as fit with at most one remaining single. Pods cannot be split.
        count, tail = divmod(slots, 2)
        return tuple(max(a * slots, b * count + a * tail) for a, b in zip(singles, pairs))

    step = 1 if singles[0] else 2
    low, high = 0, devices // step
    while low < high:
        middle = (low + high + 1) // 2
        if all(cost <= budget for cost, budget in zip(peak(middle * step), available)):
            low = middle
        else:
            high = middle - 1
    slots = low * step
    # One remaining node slot here still permits one complete, individually sized two-device Pod.
    if slots == 1 and pairs[0]:
        return slots, tuple(max(a, b) for a, b in zip(singles, pairs))
    return slots, peak(slots)


def size_nodes(sized, gpu_limit, mode_limits, *, serial_gpu=False):
    """Reserve enough for the largest allowed mix on each potential destination."""
    counts = {"cpu": 0, "gpu": 0}
    modes = dict.fromkeys(mode_limits, 0)
    details = []
    for step, name, node, cpu_profiles, gpu_profiles, free, cost in sized:
        allocated = node["status"]["allocatable"]
        gpu_slots = 0
        if gpu_profiles:
            # The verified selector places a node in exactly one of the two pools.
            mode, = {p.gpu_class.sharing for p in gpu_profiles}
        if gpu_profiles and serial_gpu:
            # Only one Pod runs in the whole pool. Any matching node can be its destination.
            gpu_slots = 1
            peak = map(max, zip(*(job_cost(p) for p in gpu_profiles)))
            free = tuple(total - used for total, used in zip(free, peak))
        elif gpu_profiles:
            devices = min(allocatable_gpus(node, p.gpu_class) for p in gpu_profiles)
            limit = mode_limits[mode]
            if limit is not None:
                # Any eligible destination could receive the whole quota. Reserve
                # its CPU, memory, scratch and Pods even after earlier nodes fill it.
                devices = min(devices, limit)
            available = tuple(total - reserved for total, reserved in zip(free, cost))
            gpu_slots, gpu_cost = node_gpu_reservation(gpu_profiles, devices, available)
            free = tuple(total - used for total, used in zip(free, gpu_cost))
        cpu_slots = min(int(total // used) for total, used in zip(free, cost)) if cpu_profiles else 0
        if gpu_profiles:
            credit = gpu_slots
            if not serial_gpu and mode_limits[mode] is not None:
                credit = min(credit, mode_limits[mode] - modes[mode])
                credit -= credit % step  # An odd remaining slot cannot hold a two-device-only job.
            modes[mode] += credit
        counts["cpu"] += cpu_slots
        details.append(
            {
                "node": name,
                "uid": node["metadata"]["uid"],
                "allocatable": {
                    k: allocated.get(k, "0") for k in ("cpu", "memory", "ephemeral-storage", "pods",
                                                        "nvidia.com/gpu", "nvidia.com/gpu.shared")
                },
                "cpu_jobs": cpu_slots,
                "gpu_jobs": gpu_slots,
            }
        )
    if serial_gpu:
        modes = {mode: min(1, n) for mode, n in modes.items()}
    counts["gpu"] = sum(modes.values())
    if gpu_limit is not None:
        counts["gpu"] = min(counts["gpu"], gpu_limit)
    return counts, details, modes


def capacity_plan(nodes, profiles, reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib=0, *,
                  values=None, max_cpu_jobs=None, max_gpu_slots=None, reserve_pods=0):
    if type(reserve_pods) is not int or min(reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib, reserve_pods) < 0:
        raise ValueError("Per-node reserves must be nonnegative")
    if any(v is not None and (type(v) is not int or v < 0) for v in (max_cpu_jobs, max_gpu_slots)):
        raise ValueError("Dispatch limits must be nonnegative integers")
    profiles = list(profiles)
    if len({p.id for p in profiles}) != len(profiles):
        raise ValueError("Duplicate profile in pool configuration")
    values = values or {}
    storage, _ = input_storage(values.get("clusterConfiguration", values), profiles)
    cpu_limit = bounded(max_cpu_jobs, quota_bounds(values, profiles, storage), "cpu", 0)
    eligible = []
    seen = set()
    uids = set()
    for node in nodes:
        if node.get("spec", {}).get("unschedulable") or not node_ready(node):
            continue
        name, uid = node["metadata"]["name"], node["metadata"]["uid"]
        if not name or not uid or name in seen or uid in uids:
            raise ValueError("Duplicate node in the selected inventory")
        seen.add(name)
        uids.add(uid)
        cpu_profiles, gpu_profiles = [], {}
        for profile in profiles:
            if (max_gpu_slots if profile.gpu_class else cpu_limit) == 0:
                continue
            if eligible_for(node, profile):
                if profile.gpu_class:
                    gpu_profiles[profile.id] = profile
                else:
                    cpu_profiles.append(profile)
        if cpu_profiles or gpu_profiles:
            free = node_budget(node, reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib, reserve_pods)
            cost = tuple(map(max, zip(*(job_cost(p) for p in cpu_profiles))))
            # A CPU lane that could never open here cannot reserve resources from this GPU node.
            if not cpu_profiles or any(required > total for required, total in zip(cost, free)):
                cpu_profiles, cost = [], (0,) * len(free)
            eligible.append((node, cpu_profiles, gpu_profiles, free, cost))
    keep_cpu = int(any(entry[1] for entry in eligible))
    gpu_profile_status, viable = gpu_candidates(eligible, profiles, values, storage, max_gpu_slots, keep_cpu)
    # A profile that cannot run on a single node cannot consume the shared quota
    # or crowd out cheaper, independently runnable profiles in the same pool.
    bounds = quota_bounds(values, profiles, storage, gpu_ids=viable)
    # CPU, RAM, storage and Pod quotas apply across both kinds of GPU node.
    # A device quota only bounds Pods using that exact extended resource.
    device_keys = {"exclusive": "requests.nvidia.com/gpu", "paired-time-slicing": "requests.nvidia.com/gpu.shared"}
    common = [b for b in bounds if b[1] not in device_keys.values()]
    gpu_limit = bounded(max_gpu_slots, common, "gpu", keep_cpu)
    mode_limits = {mode: bounded(gpu_limit, [b for b in bounds if b[1] == key], "gpu", keep_cpu)
                   for mode, key in device_keys.items()}
    sized = []
    for node, cpus, candidates, free, cost in eligible:
        name = node["metadata"]["name"]
        gpus = [p for key, p in candidates.items() if name in gpu_profile_status[key]["fitting_nodes"]]
        step = min((physical_gpu_slots(p) for p in gpus), default=0)
        sized.append((step, name, node, cpus, gpus, free, cost))
    if any(limit is not None for limit in mode_limits.values()):
        # Assign even-only nodes first. Leave a possible last odd slot to a
        # node that can run a single, regardless of inventory order or labels.
        sized.sort(key=lambda entry: (-entry[0], entry[1]))
    counts, details, modes = size_nodes(sized, gpu_limit, mode_limits)
    # A two-device Pod can still fit when only one single-device Pod fits.
    # Use this mode only after checking the whole job against site, quota and node limits.
    serial_gpu = counts["gpu"] == 1 and any(gpu_profile_status[key]["required_slots"] == 2 for key in viable)
    if serial_gpu:
        bounds = quota_bounds(values, profiles, storage, gpu_ids=viable, serial_gpu=True)
        counts, details, modes = size_nodes(sized, 1, mode_limits, serial_gpu=True)
    available = counts.copy()
    cpu_limit = bounded(cpu_limit, bounds, "cpu", counts["gpu"])
    if cpu_limit is not None:
        counts["cpu"] = min(cpu_limit, counts["cpu"])
    for profile in profiles:
        if profile.id in viable:
            status = gpu_profile_status[profile.id]
            demand = 1 if serial_gpu else status["required_slots"]
            if min(counts["gpu"], modes[profile.gpu_class.sharing]) < demand:
                status["blocked_by"] = "shared-pool-limit"
    identities = {name: gpu_node_digest(node) for _, name, node, _, gpus, _, _ in sized if gpus}
    bindings = {
        status["profile_sha256"]: {name: identities[name] for name in status["fitting_nodes"]}
        for status in gpu_profile_status.values() if not status["blocked_by"]
    }
    for profile in profiles:
        if profile.sha256 in bindings:
            validate_gpu_node_binding(profile, bindings[profile.sha256])
    return {
        "active_capacity": counts,
        "gpu_node_bindings": bindings,
        "gpu_node_slots": {n["node"]: n["gpu_jobs"] for n in details if n["gpu_jobs"]},
        "gpu_profiles": gpu_profile_status,
        "gpu_mode_capacity": modes,
        "serial_gpu": serial_gpu,
        "site_limits": {"cpu_jobs": max_cpu_jobs, "gpu_slots": max_gpu_slots},
        "node_capacity_after_gpu_reserve": available,
        "quotas": [
            {"scope": scope, "key": key, "capacity": str(total),
             "per_cpu_job": str(cost["cpu"]), ("per_gpu_job" if serial_gpu else "per_gpu_slot"): str(cost["gpu"])}
            for scope, key, total, cost in bounds
        ],
        "nodes": details,
        "reserve_per_node": {
            "cpu": reserve_cpu,
            "memory_mib": reserve_memory_mib,
            "ephemeral_storage_mib": reserve_ephemeral_mib,
            "pods": reserve_pods,
        },
    }


def sizing_profiles(values, *, offline):
    """Permit profile-only estimates solely for a local inventory without site settings."""
    if not isinstance(values, dict):
        raise ValueError("Expected a cluster configuration or Helm values object")
    document = values.get("clusterConfiguration", values)
    if not isinstance(document, dict) or not isinstance(document.get("profiles"), list) or not document["profiles"]:
        raise ValueError("Supply a nonempty list of profiles")
    # A partial site document must never fall back to the shorthand on a parsing failure.
    sizing_keys = {"profiles", "input_storage_classes"}
    keys = values.keys() - {"workerQuota", "namespaceQuota"}
    shorthand = keys <= sizing_keys or (keys == {"clusterConfiguration"} and document.keys() <= sizing_keys)
    if shorthand:
        if not offline:
            raise ValueError("Live sizing requires a complete cluster configuration")
        return [ClusterProfile.from_dict(p) for p in document["profiles"]], "profiles-only"
    if not isinstance(document.get("volumes"), list):
        raise ValueError("Supply the cluster volumes list, using [] for no volume mounts")
    cluster = ClusterConfiguration.from_dict(document)
    if values.get("workloadNamespace") and values["workloadNamespace"] != cluster.namespace:
        raise ValueError("Cluster namespace differs from workloadNamespace")
    profiles = list(cluster.profiles.values())
    if "workerServiceAccount" in values and any(p.service_account != values["workerServiceAccount"] for p in profiles):
        raise ValueError("Profile service account differs from workerServiceAccount")
    return profiles, "cluster-configuration"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubectl", default="kubectl")
    inventory = parser.add_mutually_exclusive_group(required=True)
    inventory.add_argument("--kubeconfig", type=Path)
    inventory.add_argument("--node-inventory", type=Path, help="Offline preview of a preselected NodeList JSON")
    parser.add_argument("--node-selector")
    parser.add_argument("--config", type=Path, required=True,
                        help="Cluster configuration or JSON Helm values. Profiles alone require --node-inventory.")
    parser.add_argument("--reserve-cpu", type=int, required=True)
    parser.add_argument("--reserve-memory-mib", type=int, required=True)
    parser.add_argument("--reserve-ephemeral-mib", type=int, default=0)
    parser.add_argument("--reserve-pods", type=int, default=0, help="Pod slots for other workloads on each node")
    parser.add_argument("--max-cpu-jobs", type=int, help="Site-wide CPU dispatch limit")
    parser.add_argument("--max-gpu-slots", type=int, help="Site-wide physical GPU slot limit, zero to disable")
    parser.add_argument("--apply-to", type=Path, help="Dedicated database connection file. Omit to inspect only.")
    args = parser.parse_args()
    if args.node_inventory and (args.apply_to or args.node_selector):
        parser.error("--node-inventory is preselected and cannot be used with --apply-to or --node-selector")
    if args.kubeconfig and (not args.node_selector or not args.node_selector.strip()):
        parser.error("Specify --node-selector to scope the live node query")
    try:
        config = json.loads(args.config.read_bytes())
        profiles, check = sizing_profiles(config, offline=args.node_inventory is not None)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        parser.error(f"Invalid pool configuration: {exc}")
    if args.node_inventory:
        node_list = json.loads(args.node_inventory.read_bytes())
    else:
        node_list = json.loads(subprocess.check_output(
            [args.kubectl, "--kubeconfig", str(args.kubeconfig), "get", "nodes", "-l", args.node_selector, "-o", "json"]
        ))
    metadata = node_list.get("metadata") or {}
    if metadata.get("continue") or metadata.get("remainingItemCount", 0):
        parser.error("Complete the paginated node inventory before sizing the pools")
    report = capacity_plan(
        node_list["items"], profiles, args.reserve_cpu, args.reserve_memory_mib, args.reserve_ephemeral_mib,
        reserve_pods=args.reserve_pods, values=config, max_cpu_jobs=args.max_cpu_jobs, max_gpu_slots=args.max_gpu_slots,
    )
    report["inventory_source"] = "offline" if args.node_inventory else "kubectl"
    report["configuration_check"] = check
    if args.apply_to:
        with connect(args.apply_to) as db, db.transaction():
            require_schema(db)
            before = {
                name: sizing for name, *sizing in db.execute(
                    "SELECT id,active_capacity,gpu_profile_digests,serial_gpu,exclusive_gpu_capacity,paired_gpu_capacity,"
                    "gpu_node_bindings,gpu_node_slots "
                    "FROM execution_pools ORDER BY id FOR UPDATE"
                ).fetchall()
            }
            allowed = sorted(report["gpu_node_bindings"])
            for lane, value in report["active_capacity"].items():
                if lane not in before:
                    raise ValueError(f"Missing configured dispatch lane {lane}")
                modes = report["gpu_mode_capacity"] if lane == "gpu" else {}
                db.execute(
                    "UPDATE execution_pools SET active_capacity=%s,gpu_profile_digests=%s,serial_gpu=%s,"
                    "exclusive_gpu_capacity=%s,paired_gpu_capacity=%s,gpu_node_bindings=%s::jsonb,"
                    "gpu_node_slots=%s::jsonb WHERE id=%s",
                    (value, allowed if lane == "gpu" else None, lane == "gpu" and report["serial_gpu"],
                     modes.get("exclusive"), modes.get("paired-time-slicing"),
                     json.dumps(report["gpu_node_bindings"]) if lane == "gpu" else None,
                     json.dumps(report["gpu_node_slots"]) if lane == "gpu" else None, lane),
                )
            report["previous_capacity"] = {k: v[0] for k, v in before.items()}
            report["previous_gpu_profile_digests"] = before["gpu"][1]
            report["previous_gpu_node_bindings"] = before["gpu"][5]
            report["previous_gpu_node_slots"] = before["gpu"][6]
            report["previous_serial_gpu"] = before["gpu"][2]
            report["previous_gpu_mode_capacity"] = {"exclusive": before["gpu"][3], "paired-time-slicing": before["gpu"][4]}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
