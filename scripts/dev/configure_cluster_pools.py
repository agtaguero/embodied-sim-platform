"""Size PostgreSQL dispatch lanes from a dedicated K8s pool and operator reserves."""

import argparse
import math
import json
from pathlib import Path
import subprocess

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.models import resource_quantity
from local_platform.cluster_execution.profile_v2 import REQUIRED
from local_platform.persistence.postgres import connect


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


def capacity_plan(nodes, profiles, reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib=0):
    if min(reserve_cpu, reserve_memory_mib, reserve_ephemeral_mib) < 0:
        raise ValueError("Per-node reserves must be nonnegative")
    counts = {"cpu": 0, "gpu": 0}
    details = []
    for node in nodes:
        status = node["status"]
        if node.get("spec", {}).get("unschedulable") or not any(
            c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", [])
        ):
            continue
        cpu_profiles, gpu_profiles = [], []
        for profile in profiles:
            if eligible_for(node, profile):
                (gpu_profiles if profile.gpu_class else cpu_profiles).append(profile)
        if not cpu_profiles and not gpu_profiles:
            continue
        allocated = status["allocatable"]
        cpu = max(0, resource_quantity(allocated["cpu"]) - reserve_cpu)
        ram = max(0, int(resource_quantity(allocated["memory"]) // (1024**2)) - reserve_memory_mib)
        disk = max(
            0, int(resource_quantity(allocated.get("ephemeral-storage", "0")) // (1024**2)) - reserve_ephemeral_mib
        )
        cpu_cost = max((p.resources.cpu_slots for p in cpu_profiles), default=0)
        cpu_ram = max((p.resources.memory_mib for p in cpu_profiles), default=0)
        cpu_disk = max((p.resources.ephemeral_storage_mib for p in cpu_profiles), default=0)
        gpu_slots = 0
        if gpu_profiles:
            physical = min(p.gpu_class.verified_device_count(node) for p in gpu_profiles)
            devices = int(allocated.get("nvidia.com/gpu", 0))
            if not 0 <= devices <= physical:
                raise ValueError("Allocatable GPUs exceed the validated exclusive device inventory")
            def units(profile):
                topology = (profile.policy or {}).get("topology")
                if not isinstance(topology, dict):
                    return 1
                from local_platform.cluster_execution.profile_v2 import peer_role
                peer = topology[peer_role(topology) + "_resources"]["gpu_memory_mib"]
                return max(1, int(peer > 0) + int(profile.resources.gpu_memory_mib > peer))
            gpu_cost = max(math.ceil(p.resources.cpu_slots / units(p)) for p in gpu_profiles)
            gpu_ram = max(math.ceil(p.resources.memory_mib / units(p)) for p in gpu_profiles)
            gpu_disk = max(math.ceil(p.resources.ephemeral_storage_mib / units(p)) for p in gpu_profiles)
            gpu_slots = max(
                0,
                min(
                    devices,
                    int((cpu - cpu_cost) // gpu_cost),
                    (ram - cpu_ram) // gpu_ram,
                    (disk - cpu_disk) // gpu_disk,
                ),
            )
            cpu -= gpu_slots * gpu_cost
            ram -= gpu_slots * gpu_ram
            disk -= gpu_slots * gpu_disk
        cpu_slots = min(int(cpu // cpu_cost), ram // cpu_ram, disk // cpu_disk) if cpu_profiles else 0
        counts["gpu"] += gpu_slots
        counts["cpu"] += cpu_slots
        details.append(
            {
                "node": node["metadata"]["name"],
                "uid": node["metadata"]["uid"],
                "allocatable": {
                    k: allocated.get(k, "0") for k in ("cpu", "memory", "ephemeral-storage", "nvidia.com/gpu")
                },
                "cpu_jobs": cpu_slots,
                "gpu_jobs": gpu_slots,
            }
        )
    return {
        "active_capacity": counts,
        "nodes": details,
        "reserve_per_node": {
            "cpu": reserve_cpu,
            "memory_mib": reserve_memory_mib,
            "ephemeral_storage_mib": reserve_ephemeral_mib,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--node-selector", required=True)
    parser.add_argument("--config", type=Path, required=True, help="Cluster configuration or JSON Helm values")
    parser.add_argument("--reserve-cpu", type=int, required=True)
    parser.add_argument("--reserve-memory-mib", type=int, required=True)
    parser.add_argument("--reserve-ephemeral-mib", type=int, default=0)
    parser.add_argument("--apply-to", type=Path, help="Dedicated database connection file. Omit to inspect only.")
    args = parser.parse_args()
    node_list = json.loads(
        subprocess.check_output(
            [args.kubectl, "--kubeconfig", str(args.kubeconfig), "get", "nodes", "-l", args.node_selector, "-o", "json"]
        )
    )
    config = json.loads(args.config.read_bytes())
    profiles = [ClusterProfile.from_dict(p) for p in config.get("clusterConfiguration", config)["profiles"]]
    report = capacity_plan(
        node_list["items"], profiles, args.reserve_cpu, args.reserve_memory_mib, args.reserve_ephemeral_mib
    )
    if args.apply_to:
        with connect(args.apply_to) as db, db.transaction():
            before = dict(
                db.execute("SELECT id,active_capacity FROM execution_pools ORDER BY id FOR UPDATE").fetchall()
            )
            for lane, value in report["active_capacity"].items():
                if lane not in before:
                    raise ValueError(f"Missing configured dispatch lane {lane}")
                db.execute("UPDATE execution_pools SET active_capacity=%s WHERE id=%s", (value, lane))
            report["previous_capacity"] = before
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
