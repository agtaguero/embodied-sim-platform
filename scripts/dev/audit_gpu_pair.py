"""Review a time-slicing trial, its drain and pending demand. No dispatch or clearance."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import re

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.executor import ClusterExecutor, _resources
from local_platform.cluster_execution.gpu_placement import apply_gpu_node_binding
from local_platform.cluster_execution.models import AttemptFenced, document_digest, resource_quantity
from local_platform.cluster_execution.profile_v2 import (
    container_resources, effective_placement, peer_role, verify_placement,
)
from local_platform.cluster_execution.protocol import AttemptProtocol
from scripts.dev.check_gpu_pair import (
    METRICS, MODE, SHARED, _pod_requests, claims_devices, has_device,
    inspect_pair, inspect_pods, pod_exit_evidence, pod_state, profile_digest_key, trial_quota_and_site,
)
from scripts.dev.gpu_pair_records import PeerLaunch, Review, inspect_bindings, inspect_jobs


def _physical_card(card):
    if not isinstance(card, str) or not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", card):
        raise ValueError("Expected a complete physical GPU UUID from the node inventory")
    return card


def _plans(profile):
    topology = profile.policy["topology"]
    role = peer_role(topology)
    primary = container_resources(profile.resources.to_dict(), topology)
    return {"worker": (profile.image, primary), role: (topology[role + "_image"], topology[role + "_resources"])}


def _device_reading(part, resources, card, physical):
    available = part.get("ephemeral_storage_free_mib")
    if (part.get("ephemeral_storage_evidence") != "filesystem_free_bytes_not_cgroup_quota"
            or type(available) is not int or available < resources["ephemeral_storage_mib"]):
        raise ValueError("Missing filesystem reading or insufficient space at trial startup")
    device = part["gpu_devices"][0]
    if (device["uuid"].lower() != card.lower() or device["memory_total_mib"] != physical
            or device["memory_free_mib"] > physical):
        raise ValueError("Trial devices or VRAM readings differ from the independent node inventory")
    return device["memory_free_mib"]


def _devices(profile, witness, physical):
    """Keep the existing per-container bootstrap checks. Do not change exclusive-pair admission."""
    card = _physical_card(witness["gpu_uuid"])
    plans = _plans(profile)
    role = peer_role(profile.policy["topology"])
    data = witness["evidence"]
    if set(data) & {"policy", "simulator"} != {role}:
        raise ValueError("Bootstrap peer differs from the trial")
    free = {}
    for name, (image, resources) in plans.items():
        part = data if name == "worker" else data[name]
        AttemptProtocol._validate_container(resources, image, part)
        free[name] = _device_reading(part, resources, card, physical)
    return plans, free


def _observed_pod(node, inventory, witness, *, done, deleting=False):
    occupancy = inspect_pods(node, inventory)
    # The original Pod is still a blocker at the deletion sample, even after both exits.
    if occupancy.get("bound_blockers") != int(not done or deleting) or occupancy["pods"]["unassigned"]:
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
    objects = 0
    for item in inventory["items"]:
        other = item["metadata"]
        if other["namespace"] != meta["namespace"]:
            continue
        objects += 1  # count/pods includes retained objects, even on a different node.
        if other["uid"] != meta["uid"] and (
            any(o.get("uid") == witness["job_uid"] for o in other.get("ownerReferences", []))
            or pod_state(item)[1] != "completed"
        ):
            raise ValueError("Extra trial Job Pod or competing Pod in the dedicated namespace")
    if deleting:
        if (not _instant(meta.get("deletionTimestamp")) or pod_exit_evidence(pod) != (True, True)):
            raise ValueError("Cancellation requires complete exit evidence for the original deleting Pod")
    elif (pod_state(pod) != (True, "completed" if done else "active")
          or not done and status.get("phase") != "Running"):
        raise ValueError("Trial needs a running Pod followed by complete exit evidence")
    return pod, objects


def _instant(value):
    """Compare RFC3339 instants without truncating sub-microsecond kubelet evidence."""
    if not isinstance(value, str):
        return None
    parts = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value)
    if not parts:
        return None
    seconds, fraction, offset = parts.groups()
    try:
        return datetime.fromisoformat(seconds + ("+00:00" if offset == "Z" else offset)), int((fraction or "").ljust(9, "0"))
    except ValueError:
        return None


def _interval(row):
    record = row["state"]["terminated"]
    start, end = _instant(record.get("startedAt")), _instant(record.get("finishedAt"))
    if not start or not end or start >= end:
        return None, None, False
    # A previous instance may have started earlier, but keep any visible overlap.
    complete = (type(row.get("restartCount")) is int and row["restartCount"] == 0 and not row.get("lastState")
                and record.get("containerID", row.get("containerID")) == row.get("containerID"))
    return start, end, complete


def _window(pod):
    """Bound this Pod's observed occupancy, including initialization and any debug containers."""
    status = pod["status"]
    intervals = []
    complete = True
    for group in ("initContainerStatuses", "containerStatuses", "ephemeralContainerStatuses"):
        for row in status.get(group, []):
            start, end, intact = _interval(row)
            complete &= intact
            if start:
                intervals.append((start, end))
    if not intervals:
        return None, None, False
    return min(start for start, _ in intervals), max(end for _, end in intervals), complete


def _running_window(first, last):
    start, end, complete = _window(last)
    # The CPU initializer ran while the Pod already held both device requests. A
    # changed final record cannot erase an earlier observation of contention.
    init_end = None
    if first["status"].get("initContainerStatuses") or last["status"].get("initContainerStatuses"):
        before, after = (pod["status"]["initContainerStatuses"][0] for pod in (first, last))
        init_start, init_end, intact = _interval(before)
        if (not intact or (init_start, init_end, intact) != _interval(after)
                or any(before.get(key) != after.get(key) for key in ("containerID", "imageID"))):
            complete = False
        if init_start and (not start or init_start < start):
            start, end = init_start, end or init_end
    final = {row["name"]: row["state"]["terminated"] for row in last["status"]["containerStatuses"]}
    intervals = []
    for record in first["status"]["containerStatuses"]:
        terminated = final[record["name"]]
        low = _instant(terminated.get("startedAt"))
        high = _instant(terminated.get("finishedAt"))
        running = _instant(record["state"]["running"].get("startedAt"))
        if not running or low != running or not high or (init_end and init_end > running):
            complete = False
        else:
            intervals.append((low, high))
    if intervals and max(low for low, _ in intervals) >= min(high for _, high in intervals):
        complete = False
    return start, end, complete


def _device_windows(first, trial, active, finished, *additional, drained=None):
    # A competing Pod can start and finish between the two samples. Count it once
    # by UID. Its terminal status establishes exit, not the absence of contention.
    uid, node = trial["metadata"]["uid"], trial["spec"]["nodeName"]
    start, end, complete = _running_window(first, trial)
    others = defaultdict(set)
    initial = {}
    for snapshot in (active, finished, *additional, drained):
        if snapshot is None:
            continue
        for item in snapshot["items"]:
            meta = item["metadata"]
            other = meta["uid"]
            if other == uid:
                continue
            placement = item["spec"].get("nodeName")
            local_exit = (not placement or placement == node) and pod_state(item) == (True, "completed")
            identity = meta["namespace"], meta["name"], placement
            if other not in initial:
                initial[other] = identity
            elif local_exit or other in others:
                # The same UID cannot exit here and also be queued for an incompatible pool.
                if not local_exit or other not in others or initial[other] != identity:
                    others[other].add((None, None, False))
            if local_exit:
                others[other].add(_window(item) if placement else (None, None, False))

    overlap = unknown = later = 0
    for windows in others.values():
        if any(start and low and start < high and low < end for low, high, _ in windows):
            overlap += 1
            continue
        low, high, observed = next(iter(windows))
        # Equal timestamps may have been rounded to the same second.
        if not complete or len(windows) != 1 or not observed or start == high or low == end:
            unknown += 1
        elif end < low:
            later += 1
    state = "insufficient-evidence" if unknown or not complete else "no-overlap-in-snapshots"
    report = {"state": "overlap-observed" if overlap else state, "trial_window_complete": complete,
              "completed_others": len(others), "overlap": overlap, "unknown": unknown}
    if drained is not None:
        report["completed_after_trial"] = later
    return report


def _different_allocation(row, expected):
    # Reported allocations may omit extended resources but cannot contradict the frozen request.
    observed = row.get("resources", {})
    return observed.get("claims") or any(
        k not in expected[key] or resource_quantity(v) != resource_quantity(expected[key][k])
        for key, amounts in (("requests", row.get("allocatedResources", {})),
                             ("requests", observed.get("requests", {})), ("limits", observed.get("limits", {})))
        for k, v in amounts.items()
    )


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
    return _paired_containers(pod, plans, done=done)


def _paired_containers(pod, plans, *, done):
    spec, status = pod["spec"], pod["status"]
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
        expected = _resources(resources, gpu_resource=SHARED)
        ClusterExecutor._validate_resources(container["resources"], expected)
        if _different_allocation(row, expected):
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


def _init_contract(init, resources, image, blocked, missing):
    if image is not None:
        if not init.get("image"):
            missing.add("init-image")
        elif init["image"] != image:
            blocked.add("init-image")
    if not init.get("resources"):
        missing.add("init-reservation")
    else:
        try:
            ClusterExecutor._validate_resources(init["resources"], resources)
        except AttemptFenced:
            blocked.add("init-reservation")


def _trial_contract(profile, pods, quota, values, priority, max_objects, launch, *, pinned_node=None,
                    node_bindings=None):
    """Compare both observations with the projected trial, never a production admission."""
    review = Review(launch)
    blocked, missing = review.blocked, review.missing
    image = dedicated_stage = None
    if quota is None:
        missing.add("trial-quota")
    else:
        if quota["namespace"] != pods[0]["metadata"]["namespace"]:
            blocked.add("trial-namespace")
        elif "count/pods" in quota["namespace_pod_limits"] and max_objects > quota["namespace_pod_limits"]["count/pods"]:
            blocked.add("trial-namespace-pod-objects")
        if quota["blocked_by"]:
            blocked.add("trial-quota")
        if quota["missing_metrics"]:
            missing.add("trial-quota")
        staging = values["clusterConfiguration"].get("input_staging_images", {})
        dedicated_stage = bool(staging.get(profile.id))
        image = staging.get(profile.id) or profile.image

    inspect_bindings(review, profile, pods, dedicated_stage)
    placement = effective_placement(profile)
    if node_bindings is not None:
        apply_gpu_node_binding(placement, node_bindings)
    elif pinned_node is not None:
        from scripts.dev.plan_gpu_probe import trial_placement
        placement.update(trial_placement(pinned_node, profile))
    elif not profile.gpu_class.paired_time_slicing:
        placement["nodeSelector"] = {**placement["nodeSelector"], MODE: "paired-time-slicing"}
    resources = _resources(profile.resources.to_dict(), gpu_resource=None)
    limit = {key: resource_quantity(resources["requests"][key]) * scale for key, scale in METRICS.items()}
    for pod in pods:
        spec = pod["spec"]
        if set(placement) - spec.keys():
            missing.add("placement")
        try:
            verify_placement(spec, {k: v for k, v in placement.items() if k in spec})
        except AttemptFenced:
            blocked.add("placement")
        if priority is not None:
            if "priority" not in spec:
                missing.add("priority-value")
            elif type(spec["priority"]) is not int or spec["priority"] != priority.get("value"):
                blocked.add("priority-value")
        if _pod_requests(pod) != limit:
            blocked.add("pod-reservation")
        if _different_allocation(pod["status"]["initContainerStatuses"][0], resources):
            blocked.add("init-reservation")
        _init_contract(spec["initContainers"][0], resources, image, blocked, missing)
    return review.report()


def _drain(review, drained, original, history):
    """Collection must not hide a retry, a retained UID or another request."""
    version = drained["metadata"]["resourceVersion"]
    if any(version == prior["metadata"]["resourceVersion"] for prior in history):
        review.blocked.add("repeated-pod-list")
    meta = original["metadata"]
    owner = next(o for o in meta["ownerReferences"] if o.get("controller") is True)
    retained = {(p["metadata"]["uid"], p["metadata"]["name"]) for p in history[0]["items"]
                if p["metadata"]["namespace"] == meta["namespace"]}
    for inventory in (history[1], drained):
        for item in inventory["items"]:
            other = item["metadata"]
            if other["uid"] == meta["uid"]:
                if inventory is drained:
                    review.blocked.add("original-pod-present")
                continue
            if (any(o.get("uid") == owner["uid"] for o in other.get("ownerReferences", []))
                    or other["namespace"] == meta["namespace"] and (other["uid"], other["name"]) not in retained):
                review.blocked.add("replacement-pod")
    if "repeated-pod-list" not in review.blocked:
        return "original-pod-present" not in review.blocked


def _project_queue(tasks, sampled_at, projection, drain, last):
    """One immutable batch in caller-supplied order. Only the reviewed profile was sized here."""
    instant = _instant(sampled_at)
    _, last_exit, _ = _window(last)
    if not tasks or instant is None or (last_exit and instant <= last_exit):
        raise ValueError("Supply task details and an RFC3339 queue observation after the trial")
    # This isolated namespace has room for one Pod. Charge the physical card and both
    # replicas in the same decision, including when the same task was observed twice.
    available = (drain["state"] == "matches-observations" and drain["original_pod_absent"] is True
                 and drain["request_headroom"] == "fits-snapshot-requests")
    seen, decisions = {}, []
    projected = None
    for index, task in enumerate(tasks, 1):
        key = task.get("task_id")
        if (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key)
                or key != task.get("id")):
            raise ValueError("Expected a v2 task detail with matching task identifiers")
        digest = document_digest(task)
        if key in seen:
            prior, position = seen[key]
            if digest != prior:
                raise ValueError("Conflicting queue observations for the same task")
            decisions.append({"state": "same-task", "position": position})
            continue
        seen[key] = digest, index
        enqueued = task.get("enqueued_at")
        since = _instant(task.get("created_at") if enqueued is None else enqueued)
        updated = _instant(task.get("updated_at"))
        deadline = _instant(task.get("queue_deadline_at"))
        attempts = task.get("attempts")
        if task.get("pool_id") != "gpu" or task.get("profile_digest") != projection["exclusive_profile_sha256"]:
            state = "outside-reviewed-profile"
        elif (task.get("status") != "QUEUED" or task.get("desired_state") != "RUN"
              or task.get("current_attempt_id", "") is not None):
            state = "not-queued"
        elif not since or not updated or not deadline or not max(since, updated) <= instant < deadline:
            state = "outside-queue-window"
        elif not isinstance(attempts, list) or any(
            not isinstance(row, dict) or type(row.get("cleanup_complete")) is not int or row["cleanup_complete"] != 1
            for row in attempts
        ):
            state = "unconfirmed-prior-cleanup"
        elif task.get("dispatch_blocker") is not None:
            state = "dispatch-blocked"
        elif not available or projected is not None:
            state = "waiting-for-pair"
        else:
            projected = index
            state = "projected-demand"
        decisions.append({"state": state})
    return {"admission": False, "reuse_authorized": False, "decisions": decisions,
            "projected_position": projected, "physical_cards": int(projected is not None),
            "shared_units": sum(projection["replicas_per_container"].values()) if projected is not None else 0}


def audit(node, plugin, document, reserve, witness, active, final_node, finished, *,
          trial_values=None, priority_class=None, protected_namespaces=None, active_job=None, finished_job=None,
          expected_warmup_seconds=None, cancelled=False, drained_node=None, drained_pods=None,
          queued_tasks=None, queue_at=None, runtime_class=None, require_node_binding=False, shared_attempt=None,
          node_bindings=None):
    """Cross-check operator-supplied records. No file here authenticates its own source."""
    if type(cancelled) is not bool:
        raise ValueError("Specify whether the trial was cancelled")
    if (queued_tasks is None) != (queue_at is None):
        raise ValueError("Supply --queued-task and --queue-at together")
    shared = shared_attempt is not None
    if node_bindings is not None and not shared:
        raise ValueError("A calibrated shared placement requires a shared attempt")
    if shared and (require_node_binding or queued_tasks is not None):
        raise ValueError("An original shared Job cannot use a projected placement or queue")
    digest_key = profile_digest_key(shared)
    binding = {"node_uid", "namespace", "job_uid", "pod_uid", digest_key, "gpu_uuid"}
    if (set(witness) != binding | {"evidence"}
            or any(not isinstance(witness[k], str) or not witness[k].strip() for k in binding)):
        raise ValueError("Supply only the independent trial bindings and the bootstrap evidence")
    evidence = trial_values, priority_class, protected_namespaces
    if any(v is not None for v in evidence) and any(v is None for v in evidence):
        raise ValueError("Supply --trial-values, --priority-class and --protect-namespace together")
    quota, site = trial_quota_and_site(document, *evidence, shared=shared) if trial_values is not None else (None, None)
    before = inspect_pair(node, plugin, document, reserve, runtime_class=runtime_class, shared=shared)
    if (witness["node_uid"] != before["node_uid"] or before["node_uid"] != final_node["metadata"]["uid"]
            or node["metadata"]["name"] != final_node["metadata"]["name"]
            or witness[digest_key] != before[digest_key]):
        raise ValueError("Node identity or frozen profile changed during trial")
    # A cordon or unhealthy node after a trial must not erase exit evidence for the same UID.
    try:
        after = inspect_pair(final_node, plugin, document, reserve, runtime_class=runtime_class, shared=shared)
        final_status = "matches" if before["vram_mib"] == after["vram_mib"] else "changed-budget"
    except ValueError as exc:
        final_status = "unavailable: " + str(exc)
    budget = before["vram_mib"]
    try:
        profile = ClusterProfile.from_dict(document)
        plans, free = _devices(profile, witness, budget["physical"])
        first, first_objects = _observed_pod(node, active, witness, done=False)
        last, last_objects = _observed_pod(final_node, finished, witness, done=True, deleting=cancelled)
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
    launch = PeerLaunch(profile, trial_values, expected_warmup_seconds, site=site)
    result = {"check": "offline-paired-observations", "admission": False, "reuse_authorized": False,
              "profile_sha256": before[digest_key], "same_physical_uuid_reported": True,
              "trial_contract": _trial_contract(profile, (first, last), quota, trial_values, priority_class,
                                                max(first_objects, last_objects), launch,
                                                pinned_node=node if require_node_binding else None,
                                                node_bindings=node_bindings),
              "job_contract": inspect_jobs(profile, (first, last), active_job, finished_job, launch, cancelled=cancelled),
              "reserved_margin_mib": budget["remaining"], "observed_free_mib": free,
              "min_free_minus_demand_mib": min(free.values()) - requested,
              "runtime_image_ids": "stable" if len(start_images) == len(end_images) == 2 else "incomplete",
              "final_node_projection": final_status, "terminal_phase": last["status"]["phase"], "exit_codes": exits}
    if shared:
        if shared_attempt["envelope"]["profile_sha256"] != before[digest_key]:
            raise ValueError("Shared startup evidence belongs to another request profile")
        # The independent device readings above must also pass the actual grant
        # checks. Keep a combined shortfall visible even for a cancelled Pod.
        required = requested + budget["reserve"]
        available = min(free.values())
        try:
            AttemptProtocol._validate_evidence(shared_attempt, witness["evidence"])
            state = "matches-bootstrap"
        except AttemptFenced:
            if available >= required:
                raise
            state = "insufficient-vram"
        result["startup"] = dict(state=state, required_free_mib=required, minimum_observed_mib=available,
                                 margin_after_reserve_mib=available - required)
    if not cancelled and drained_node is None and drained_pods is None and queued_tasks is None:
        result["device_windows"] = _device_windows(first, last, active, finished)
        return result

    # Container termination, a later all-namespace inventory and physical
    # release are separate facts. These files cannot establish the last one.
    review = Review(launch)
    for name in ("trial_contract", "job_contract"):
        review.blocked.update(result[name]["blocked_by"])
        review.missing.update(result[name]["missing"])
    if final_status != "matches":
        review.blocked.add("exit-node")
    if result["runtime_image_ids"] != "stable":
        review.missing.add("runtime-images")
    if cancelled and finished_job is not None and "malformed-job" not in review.blocked:
        if not _instant(finished_job.get("metadata", {}).get("deletionTimestamp")):
            review.blocked.add("job-deletion")
    headroom, windows, absent = "unknown", None, None
    if drained_node is None or drained_pods is None:
        review.missing.add("drain-snapshot")
    else:
        try:
            projection = inspect_pair(drained_node, plugin, document, reserve, pod_inventory=drained_pods,
                                      trial_quota=quota, runtime_class=runtime_class, shared=shared)
            if (drained_node["metadata"]["name"] != node["metadata"]["name"]
                    or projection["node_uid"] != before["node_uid"] or projection["vram_mib"] != budget):
                review.blocked.add("drain-node")
            else:
                absent = _drain(review, drained_pods, last, (active, finished))
            windows = _device_windows(first, last, active, finished, drained=drained_pods)
            balance = projection["request_headroom"]
            review.blocked.update(balance["blocked_by"])
            review.missing.update(balance["unknown"])
            if absent is not None:
                headroom = balance["state"]
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            review.blocked.add("invalid-drain-snapshot")
    windows = windows or _device_windows(first, last, active, finished)
    result["device_windows"] = windows
    if windows["overlap"] or windows.get("completed_after_trial"):
        review.blocked.add("competing-device-use")
    if windows["unknown"] or not windows["trial_window_complete"]:
        review.missing.add("device-windows")
    drain = {**review.report(), "original_pod_absent": absent, "request_headroom": headroom}
    result["cancellation" if cancelled else "drain"] = drain
    if queued_tasks is not None:
        result["queue_projection"] = _project_queue(queued_tasks, queue_at, before, drain, last)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    parser.add_argument("--trial-values", type=Path)
    parser.add_argument("--expected-warmup-seconds", type=int,
                        help="Frozen request's warmup idle seconds, or 0 for an ordinary evaluation")
    parser.add_argument("--active-job", type=Path, help="Optional batch/v1 Job snapshot while both containers ran")
    parser.add_argument("--finished-job", type=Path, help="Optional batch/v1 Job snapshot after both containers exited")
    parser.add_argument("--cancelled", action="store_true", help="Review a foreground cancellation and its Pod drain")
    parser.add_argument("--drained-node", type=Path, help="Same Node after removal of the original Pod")
    parser.add_argument("--drained-pods", type=Path, help="Full all-namespace PodList after removal of the original Pod")
    parser.add_argument("--queued-task", type=Path, action="append",
                        help="Saved GET /api/v2/tasks/{id} detail, repeat in proposed order")
    parser.add_argument("--queue-at", help="RFC3339 time of the task snapshot after both exits")
    parser.add_argument("--runtime-class", nargs=2, metavar=("FILE", "SHA256"))
    parser.add_argument("--priority-class", type=Path)
    parser.add_argument("--protect-namespace", action="append")
    args = parser.parse_args()

    def load(path):
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    try:
        result = audit(load(args.node), load(args.plugin), load(args.profile), args.reserve_vram_mib,
                       load(args.witness), load(args.active_pods), load(args.final_node), load(args.finished_pods),
                       trial_values=load(args.trial_values) if args.trial_values else None,
                       expected_warmup_seconds=args.expected_warmup_seconds,
                       cancelled=args.cancelled,
                       drained_node=load(args.drained_node) if args.drained_node else None,
                       drained_pods=load(args.drained_pods) if args.drained_pods else None,
                       queued_tasks=[load(path) for path in args.queued_task] if args.queued_task else None,
                       queue_at=args.queue_at,
                       active_job=load(args.active_job) if args.active_job else None,
                       finished_job=load(args.finished_job) if args.finished_job else None,
                       runtime_class=args.runtime_class,
                       priority_class=load(args.priority_class) if args.priority_class else None,
                       protected_namespaces=args.protect_namespace)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, IndexError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
