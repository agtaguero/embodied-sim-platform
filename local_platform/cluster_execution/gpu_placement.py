"""Keep physical-card reservations distinct from the device requests of each container."""

import re

from local_platform.execution_capacity.resources import Resources
from .models import AttemptFenced, resource_quantity
from .profile_v2 import container_resources, peer_role


def physical_gpu_id(value):
    """Use a complete device identity for every grant, including exclusive GPUs."""
    if not isinstance(value, str) or not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise AttemptFenced("Expected a complete physical GPU UUID")
    return value.lower()


def _gpu_consumers(profile):
    if profile.gpu_class is None:
        return 0
    topology = (profile.policy or {}).get("topology")
    if not isinstance(topology, dict):
        return 1
    primary = Resources.from_dict(container_resources(profile.resources.to_dict(), topology))
    companion = Resources.from_dict(topology[peer_role(topology) + "_resources"])
    return primary.gpu_count + companion.gpu_count


def exclusive_gpu_slots(profile):
    """Whole NVIDIA extended resources requested by one Pod."""
    if profile.gpu_class and profile.gpu_class.paired_time_slicing:
        return 0
    return _gpu_consumers(profile)


def physical_gpu_slots(profile):
    """Mirror execution_pool_slots for GPU profiles, including CPU-only peers."""
    if profile.gpu_class and profile.gpu_class.paired_time_slicing:
        return 1
    return _gpu_consumers(profile)


def allocatable_gpus(node, gpu_class):
    """A device can remain in capacity after the plugin marks it unhealthy."""
    physical = gpu_class.verified_device_count(node)
    other = "nvidia.com/gpu" if gpu_class.paired_time_slicing else "nvidia.com/gpu.shared"
    for field in ("capacity", "allocatable"):
        resources = node["status"].get(field, {})
        if any(resource_quantity(value) for key, value in resources.items()
               if key == other or key.startswith("nvidia.com/mig-")):
            if gpu_class.paired_time_slicing:
                raise ValueError("Paired GPU nodes must not advertise whole or partitioned devices")
            raise ValueError("Exclusive GPU nodes must not advertise shared or partitioned devices")
    count = resource_quantity(node["status"].get("allocatable", {}).get(gpu_class.resource_name, "0"))
    if gpu_class.paired_time_slicing:
        if count not in {0, 1, 2}:
            raise ValueError("Paired GPU replicas exceed the dedicated node inventory")
        return int(count == 2)
    if count > physical or count != int(count):
        raise ValueError("Allocatable GPUs must be whole devices within the validated exclusive inventory")
    return int(count)


def node_ready(node):
    conditions = node.get("status", {}).get("conditions", [])
    return (not node.get("metadata", {}).get("deletionTimestamp")
            and [c.get("status") for c in conditions if c.get("type") == "Ready"] == ["True"])
