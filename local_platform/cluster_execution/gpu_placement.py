"""Keep physical-card reservations distinct from the device requests of each container."""

from copy import deepcopy
import re

from local_platform.execution_capacity.resources import Resources
from .models import AttemptFenced, dns_label, document_digest, resource_quantity
from .profile_v2 import REQUIRED, container_resources, expressions, fields, peer_role


_GPU_LABELS = {
    "execution.sim-platform.io/gpu-sharing", "nvidia.com/gpu.product", "nvidia.com/gpu.count",
    "nvidia.com/gpu.memory", "nvidia.com/gpu.replicas", "nvidia.com/gpu.sharing-strategy",
    "nvidia.com/mig.strategy", "nvidia.com/driver.version", "nvidia.com/driver-version",
}
_DRIVER_LABEL_PREFIXES = ("nvidia.com/cuda.driver.", "nvidia.com/cuda.driver-version.")


def _node_name(value):
    if not isinstance(value, str) or len(value) > 253:
        raise ValueError("Invalid Kubernetes node name")
    for part in value.split("."):
        dns_label(part, "Kubernetes node name")
    return value


def gpu_node_digest(node):
    """Bind a calibration to stable Node inputs. Absent driver labels provide no driver evidence."""
    try:
        metadata = node["metadata"]
        name, uid = _node_name(metadata["name"]), metadata["uid"]
        allocated = node["status"]["allocatable"]
        quantities = {key: resource_quantity(allocated[key]) for key in ("cpu", "memory", "pods")}
    except (KeyError, TypeError) as exc:
        raise ValueError("Missing GPU node identity or allocatable resources") from exc
    if not isinstance(uid, str) or not uid or uid.strip() != uid:
        raise ValueError("Invalid GPU node UID")
    if quantities["pods"] != quantities["pods"].to_integral_value():
        raise ValueError("Expected a whole node Pod capacity")
    quantities["ephemeral-storage"] = resource_quantity(allocated.get("ephemeral-storage", "0"))
    labels = metadata.get("labels", {})
    if not isinstance(labels, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items()):
        raise ValueError("Invalid GPU node labels")
    return document_digest({
        "name": name, "uid": uid,
        "allocatable": {key: format(value.normalize(), "f") for key, value in quantities.items()},
        "labels": {key: value for key, value in labels.items()
                   if key in _GPU_LABELS or key.startswith(_DRIVER_LABEL_PREFIXES)},
    })


def _matching_nodes(term, bindings):
    fields(term, set(), {"matchFields", "matchExpressions"})
    selectors = term.get("matchFields", [])
    if not isinstance(selectors, list) or not (selectors or term.get("matchExpressions")):
        raise ValueError("Expected a nonempty GPU node selector term")
    try:
        expressions(term.get("matchExpressions", []), numeric=True)
    except TypeError as exc:
        raise ValueError("Invalid GPU node match expression") from exc
    names = set(bindings)
    for selector in selectors:
        keys = {"key", "operator", "values"}
        fields(selector, keys, keys)
        op, values = selector["operator"], selector["values"]
        if (selector["key"] != "metadata.name" or op not in ("In", "NotIn")
                or not isinstance(values, list) or len(values) != 1):
            raise ValueError("GPU node matchFields requires one metadata.name per In or NotIn")
        name = _node_name(values[0])
        if op == "In":
            names.intersection_update({name})
        else:
            names.discard(name)
    return names


def apply_gpu_node_binding(pod_spec, bindings):
    """Intersect each required affinity alternative with the calibrated Node names."""
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError("Expected a nonempty GPU node binding")
    for name, digest in bindings.items():
        _node_name(name)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid GPU node digest")
    if not isinstance(pod_spec, dict) or pod_spec.get("nodeName"):
        raise ValueError("Expected an unscheduled GPU Pod spec")
    # A generated Pod may still share its affinity object with the frozen profile.
    affinity = deepcopy(pod_spec.get("affinity", {}))
    if not isinstance(affinity, dict) or not isinstance(affinity.setdefault("nodeAffinity", {}), dict):
        raise ValueError("Invalid GPU node affinity")
    rules = affinity["nodeAffinity"]
    if REQUIRED in rules:
        fields(rules[REQUIRED], {"nodeSelectorTerms"}, {"nodeSelectorTerms"})
        terms = rules[REQUIRED]["nodeSelectorTerms"]
        if not isinstance(terms, list) or not terms:
            raise ValueError("Expected required GPU node selector terms")
    else:
        terms = [{}]
    bound = []
    for term in terms:
        names = _matching_nodes(term, bindings) if REQUIRED in rules else bindings
        for name in sorted(names):
            selector = {"key": "metadata.name", "operator": "In", "values": [name]}
            bound.append({**deepcopy(term), "matchFields": [selector]})
    if not bound:
        raise ValueError("No calibrated GPU node satisfies required node names")
    rules[REQUIRED] = {"nodeSelectorTerms": bound}
    pod_spec["affinity"] = affinity


def validate_gpu_node_binding(profile, bindings):
    """Reject unrenderable reservations before persisting a pool or switching releases."""
    placement = dict(profile.policy["placement"]) if profile.policy else {}
    apply_gpu_node_binding(placement, bindings)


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
