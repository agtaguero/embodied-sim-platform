"""Compare one isolated time-slicing trial with two Pod inventories. No dispatch or clearance."""

import argparse
import json
from pathlib import Path
import re

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.executor import ClusterExecutor, _resources
from local_platform.cluster_execution.models import AttemptFenced, resource_quantity
from local_platform.cluster_execution.profile_v2 import container_resources, peer_role
from local_platform.cluster_execution.protocol import AttemptProtocol
from scripts.dev.check_gpu_pair import (
    GPU, SHARED, _pod_requests, claims_devices, has_device, inspect_pair, inspect_pods, pod_state,
)


def _devices(profile, witness, physical):
    """Keep the existing per-container bootstrap checks. Do not change exclusive-pair admission."""
    card = witness["gpu_uuid"]
    if not isinstance(card, str) or not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", card):
        raise ValueError("Expected a complete physical GPU UUID from the node inventory")
    topology = profile.policy["topology"]
    role = peer_role(topology)
    primary = container_resources(profile.resources.to_dict(), topology)
    plans = {"worker": (profile.image, primary), role: (topology[role + "_image"], topology[role + "_resources"])}
    data = witness["evidence"]
    if set(data) & {"policy", "simulator"} != {role}:
        raise ValueError("Bootstrap peer differs from the trial")
    free = {}
    for name, (image, resources) in plans.items():
        part = data if name == "worker" else data[name]
        AttemptProtocol._validate_container(resources, image, part)
        available = part.get("ephemeral_storage_free_mib")
        if (part.get("ephemeral_storage_evidence") != "filesystem_free_bytes_not_cgroup_quota"
                or type(available) is not int or available < resources["ephemeral_storage_mib"]):
            raise ValueError("Missing filesystem reading or insufficient space at trial startup")
        device = part["gpu_devices"][0]
        if (device["uuid"].lower() != card.lower() or device["memory_total_mib"] != physical
                or device["memory_free_mib"] > physical):
            raise ValueError("Trial devices or VRAM readings differ from the independent node inventory")
        free[name] = device["memory_free_mib"]
    return plans, free


def _observed_pod(node, inventory, witness, *, done):
    occupancy = inspect_pods(node, inventory)
    if occupancy.get("bound_blockers") != int(not done) or occupancy["pods"]["unassigned"]:
        raise ValueError("Unexpected device occupancy or unassigned GPU requests during trial")
    matches = [pod for pod in inventory["items"] if pod["metadata"]["uid"] == witness["pod_uid"]]
    if len(matches) != 1:
        raise ValueError("Missing the original trial Pod, absence is not an exit record")
    pod = matches[0]
    meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
    owners = [o for o in meta.get("ownerReferences", []) if o.get("controller") is True]
    if (meta["namespace"] != witness["namespace"] or spec.get("nodeName") != node["metadata"]["name"]
            or len(owners) != 1 or owners[0].get("kind") != "Job" or owners[0].get("uid") != witness["job_uid"]):
        raise ValueError("Trial namespace, Job owner or node differs")
    for item in inventory["items"]:
        other = item["metadata"]
        if other["uid"] != meta["uid"] and other["namespace"] == meta["namespace"] and (
            any(o.get("uid") == witness["job_uid"] for o in other.get("ownerReferences", []))
            or pod_state(item)[1] != "completed"
        ):
            raise ValueError("Extra trial Job Pod or competing Pod in the dedicated namespace")
    if (pod_state(pod) != (True, "completed" if done else "active")
            or not done and status.get("phase") != "Running"):
        raise ValueError("Trial needs a running Pod followed by complete exit evidence")
    return pod


def _containers(pod, plans, *, done):
    spec, status = pod["spec"], pod["status"]
    initial = spec.get("initContainers", [])
    if (spec.get("restartPolicy") != "Never" or spec.get("ephemeralContainers") or _pod_requests(pod) is None
            or spec.get("resourceClaims") or status.get("resourceClaimStatuses") or status.get("ephemeralContainerStatuses")
            or has_device(spec.get("overhead", {})) or len(initial) != 1
            or initial[0].get("name") != "stage-inputs" or "restartPolicy" in initial[0]
            or claims_devices(initial[0].get("resources", {}))):
        raise ValueError("Unexpected trial Pod budget, restart policy or device claim")
    init_status = status.get("initContainerStatuses", [])
    if (len(init_status) != 1 or init_status[0]["name"] != initial[0]["name"]
            or has_device(init_status[0].get("allocatedResources", {}))
            or claims_devices(init_status[0].get("resources", {}))
            or set(init_status[0].get("state", {})) != {"terminated"}
            or init_status[0]["state"]["terminated"].get("reason") in {"NodeLost", "ContainerStatusUnknown"}
            or type(init_status[0]["state"]["terminated"].get("exitCode")) is not int
            or init_status[0]["state"]["terminated"]["exitCode"] != 0):
        raise ValueError("Missing successful CPU initialization for this trial")
    actual = status["containerStatuses"]
    records = {c["name"]: c for c in actual}
    if (len(spec["containers"]) != 2 or len(actual) != 2 or set(records) != plans.keys()
            or {c["name"] for c in spec["containers"]} != plans.keys()):
        raise ValueError("Expected exactly the original two trial containers")
    ids, images, exits = {}, {}, {}
    for container in spec["containers"]:
        name = container["name"]
        image, resources = plans[name]
        row = records[name]
        if (container["image"] != image or "restartPolicy" in container or type(row.get("restartCount")) is not int
                or row["restartCount"] != 0 or row.get("lastState")
                or not isinstance(row.get("containerID"), str) or not row["containerID"].strip()):
            raise ValueError("Trial container image or instance differs")
        expected = _resources(resources)
        for values in expected.values():
            values[SHARED] = values.pop(GPU)
        ClusterExecutor._validate_resources(container["resources"], expected)
        # Reported allocations may omit extended resources, but cannot contradict the frozen request.
        observed = row.get("resources", {})
        if observed.get("claims") or any(
            k not in expected[key] or resource_quantity(v) != resource_quantity(expected[key][k])
            for key, amounts in (("requests", row.get("allocatedResources", {})),
                                 ("requests", observed.get("requests", {})), ("limits", observed.get("limits", {})))
            for k, v in amounts.items()
        ):
            raise ValueError("Observed container allocation differs from the trial")
        state = row["state"]
        if set(state) != ({"terminated"} if done else {"running"}):
            raise ValueError("Trial container has no confirmed running or terminated state")
        ids[name] = row["containerID"]
        if row.get("imageID"):
            if not isinstance(row["imageID"], str) or not row["imageID"].strip():
                raise ValueError("Invalid runtime image identity")
            images[name] = row["imageID"]
        if done:
            ended = state["terminated"]
            if ended.get("containerID", ids[name]) != ids[name]:
                raise ValueError("Conflicting termination identity")
            exits[name] = ended["exitCode"]
    if len(set(ids.values())) != 2:
        raise ValueError("Expected different runtime IDs for both trial containers")
    return ids, images, exits


def audit(node, plugin, document, reserve, witness, active, final_node, finished):
    """Cross-check operator-supplied records. No file here authenticates its own source."""
    binding = {"node_uid", "namespace", "job_uid", "pod_uid", "exclusive_profile_sha256", "gpu_uuid"}
    if (set(witness) != binding | {"evidence"}
            or any(not isinstance(witness[k], str) or not witness[k].strip() for k in binding)):
        raise ValueError("Supply only the independent trial bindings and the bootstrap evidence")
    before = inspect_pair(node, plugin, document, reserve)
    if (witness["node_uid"] != before["node_uid"] or before["node_uid"] != final_node["metadata"]["uid"]
            or node["metadata"]["name"] != final_node["metadata"]["name"]
            or witness["exclusive_profile_sha256"] != before["exclusive_profile_sha256"]):
        raise ValueError("Node identity or frozen profile changed during trial")
    # A cordon or unhealthy node after a trial must not erase exit evidence for the same UID.
    try:
        after = inspect_pair(final_node, plugin, document, reserve)
        final_status = "matches" if before["vram_mib"] == after["vram_mib"] else "changed-budget"
    except ValueError as exc:
        final_status = "unavailable: " + str(exc)
    budget = before["vram_mib"]
    try:
        plans, free = _devices(ClusterProfile.from_dict(document), witness, budget["physical"])
        first = _observed_pod(node, active, witness, done=False)
        last = _observed_pod(final_node, finished, witness, done=True)
        start_ids, start_images, _ = _containers(first, plans, done=False)
        end_ids, end_images, exits = _containers(last, plans, done=True)
    except AttemptFenced as exc:
        raise ValueError(str(exc)) from exc
    if any(start_images[k] != end_images[k] for k in start_images.keys() & end_images.keys()):
        raise ValueError("Runtime image ID changed on the same trial container")
    if last["status"]["phase"] == "Succeeded" and any(exits.values()):
        raise ValueError("Succeeded trial Pod has a failed container")
    if (active["metadata"]["resourceVersion"] == finished["metadata"]["resourceVersion"]
            or first["metadata"]["name"] != last["metadata"]["name"] or start_ids != end_ids):
        raise ValueError("Expected two snapshots of the same Pod and container instances")
    # The measurements may be asynchronous. Do not sum free memory or charge the reserve twice.
    requested = sum(resources["gpu_memory_mib"] for _, resources in plans.values())
    return {"check": "offline-paired-observations", "admission": False, "reuse_authorized": False,
            "profile_sha256": before["exclusive_profile_sha256"], "same_physical_uuid_reported": True,
            "reserved_margin_mib": budget["remaining"], "observed_free_mib": free,
            "min_free_minus_demand_mib": min(free.values()) - requested,
            "runtime_image_ids": "stable" if len(start_images) == len(end_images) == 2 else "incomplete",
            "final_node_projection": final_status, "terminal_phase": last["status"]["phase"], "exit_codes": exits}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    args = parser.parse_args()

    def load(path):
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    try:
        result = audit(load(args.node), load(args.plugin), load(args.profile), args.reserve_vram_mib,
                       load(args.witness), load(args.active_pods), load(args.final_node), load(args.finished_pods))
    except (OSError, ValueError, KeyError, AttributeError, TypeError, IndexError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
