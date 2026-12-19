"""Read a Chart quota and charge one worker Pod. No database writes or cluster calls."""

from local_platform.cluster_execution.models import resource_quantity


def node_pod_capacity(allocatable):
    raw = allocatable.get("pods")
    if raw is None:
        return None
    slots = resource_quantity(raw)
    if slots != int(slots):
        raise ValueError("Expected a whole node Pod capacity")
    return int(slots)


def quota_limit(group, key, quantity):
    name, storage_class = quota_resource(group, key)
    total = resource_quantity(quantity)
    if name not in {"cpu", "memory", "ephemeral-storage", "requests.storage"} and total != int(total):
        raise ValueError(f"Expected a whole number for {key}")
    return name, storage_class, total


def pod_demand(request, claim, *, whole, shared):
    """The initializer uses the aggregate request without devices. A pair consumes one Pod."""
    storage = 0
    if claim:
        from local_platform.cluster_execution.executor import input_claim_mib
        storage = input_claim_mib(request.ephemeral_storage_mib) * 2**20
    return {
        "cpu": request.cpu_slots, "memory": request.memory_mib * 2**20,
        "ephemeral-storage": request.ephemeral_storage_mib * 2**20,
        "pods": 1, "count/pods": 1, "requests.nvidia.com/gpu": whole,
        "requests.nvidia.com/gpu.shared": shared, "persistentvolumeclaims": int(claim),
        "requests.storage": storage,
    }


def quota_resource(group, key):
    """Return the metered resource and optional storage class of one quota."""
    if key == "pods":
        return "pods", None
    namespace = group == "namespaceQuota"
    names = ("cpu", "memory", "ephemeral-storage") if namespace else ("cpu", "memory")
    for name in names:
        if key in (name, "requests." + name, "limits." + name):
            return name, None
    if namespace:
        if key in {"count/pods", "requests.nvidia.com/gpu", "requests.nvidia.com/gpu.shared"}:
            return key, None
        storage, sep, metric = key.rpartition(".storageclass.storage.k8s.io/")
        if (not sep or storage) and metric in {"requests.storage", "persistentvolumeclaims"}:
            return metric, storage or None
    raise ValueError(f"Unsupported dispatch quota {group}.{key}")
