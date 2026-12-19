"""Inspect an offline two-container time-slicing proposal. Never admit or dispatch work."""

import argparse
import json
from pathlib import Path

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.models import resource_quantity
from local_platform.cluster_execution.profile_v2 import container_resources, peer_role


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


def inspect_pair(node, plugin, document, reserve_vram_mib):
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
        "check": "offline-capacity-only",
        "admission": False,
        "node_uid": node["metadata"]["uid"],
        "profile": profile.id,
        "exclusive_profile_sha256": profile.sha256,
        "shared_resource": SHARED,
        "replicas_per_container": {"primary": 1, role: 1},
        "vram_mib": {"physical": memory, "budget": budget, "primary": primary, role: other,
                     "reserve": reserve_vram_mib, "remaining": remainder},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True, help="Single Kubernetes Node JSON snapshot")
    parser.add_argument("--plugin", type=Path, required=True, help="NVIDIA device plugin v1 JSON configuration")
    parser.add_argument("--profile", type=Path, required=True, help="Existing exclusive paired profile v2 JSON")
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    args = parser.parse_args()
    try:
        node, plugin, profile = (json.loads(path.read_bytes()) for path in (args.node, args.plugin, args.profile))
        report = inspect_pair(node, plugin, profile, args.reserve_vram_mib)
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
