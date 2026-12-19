"""Controller-side whole-device accounting for one Kubernetes Pod on one node."""

from local_platform.execution_capacity.resources import Resources
from .models import resource_quantity
from .profile_v2 import container_resources, peer_role


def exclusive_gpu_slots(profile):
    """Mirror execution_pool_slots for GPU profiles, including CPU-only peers."""
    if profile.gpu_class is None:
        return 0
    topology = (profile.policy or {}).get("topology")
    if not isinstance(topology, dict):
        return 1
    primary = Resources.from_dict(container_resources(profile.resources.to_dict(), topology))
    companion = Resources.from_dict(topology[peer_role(topology) + "_resources"])
    return primary.gpu_count + companion.gpu_count


def allocatable_gpus(node, gpu_class):
    """A device can remain in capacity after the plugin marks it unhealthy."""
    physical = gpu_class.verified_device_count(node)
    for field in ("capacity", "allocatable"):
        resources = node["status"].get(field, {})
        if any(resource_quantity(value) for key, value in resources.items()
               if key == "nvidia.com/gpu.shared" or key.startswith("nvidia.com/mig-")):
            raise ValueError("Exclusive GPU nodes must not advertise shared or partitioned devices")
    count = resource_quantity(node["status"].get("allocatable", {}).get(gpu_class.resource_name, "0"))
    if count > physical or count != int(count):
        raise ValueError("Allocatable GPUs must be whole devices within the validated exclusive inventory")
    return int(count)


def node_ready(node):
    conditions = node.get("status", {}).get("conditions", [])
    return (not node.get("metadata", {}).get("deletionTimestamp")
            and [c.get("status") for c in conditions if c.get("type") == "Ready"] == ["True"])
