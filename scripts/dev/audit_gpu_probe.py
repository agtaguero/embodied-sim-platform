"""Check saved CUDA probe observations against their draft. No submission, clearance or business evidence."""

import argparse
from copy import deepcopy
import json

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.executor import ClusterExecutor, _contains
from local_platform.cluster_execution.models import AttemptFenced, resource_quantity
from local_platform.cluster_execution.profile_v2 import verify_placement
from local_platform.cluster_execution.protocol import AttemptProtocol
from scripts.dev import audit_gpu_pair as pair, check_gpu_pair as check, plan_gpu_probe as probe
from scripts.dev.build_staged_image import _unique, pinned
from scripts.dev.gpu_pair_records import Review, _owner, _status, projected_devices


def _spec(actual, expected, *, template):
    """Account for API defaults and quantity normalization without ignoring extra launch or device inputs."""
    spec = deepcopy(actual)
    if (any(spec.get(k) for k in ("initContainers", "ephemeralContainers", "hostPID", "hostIPC", "hostNetwork",
                                 "shareProcessNamespace", "resources", "resourceClaims", "overhead", "schedulingGates"))
            or template and spec.get("nodeName") or spec.get("schedulerName", "default-scheduler") != "default-scheduler"):
        raise ValueError("Unplanned Pod inputs")
    verify_placement(spec, expected)
    # Only Kubernetes' standard NoExecute defaults may accompany the declared tolerations.
    if "tolerations" in expected:
        spec["tolerations"] = expected["tolerations"]
    for container, plan in zip(spec["containers"], expected["containers"], strict=True):
        ClusterExecutor._validate_launch(container, plan)
        ClusterExecutor._validate_resources(container["resources"], plan["resources"])
        container["resources"] = plan["resources"]
        if container.get("volumeDevices") or any(m.get(k) for m in container["volumeMounts"]
                                                for k in ("subPath", "subPathExpr", "readOnly", "mountPropagation")):
            raise ValueError("Unplanned probe mounts")
    for volume, plan in zip(spec["volumes"], expected["volumes"], strict=True):
        scratch = volume["emptyDir"]
        size = plan["emptyDir"]["sizeLimit"]
        if (set(volume) != {"name", "emptyDir"} or scratch.get("medium")
                or resource_quantity(scratch["sizeLimit"]) != resource_quantity(size)):
            raise ValueError("Unplanned scratch volume")
        scratch["sizeLimit"] = size
    if not _contains(spec, expected):
        raise ValueError("Pod differs from probe draft")


def _job(review, job, pod, expected, *, deleting):
    meta, spec = job["metadata"], job["spec"]
    version = meta.get("resourceVersion")
    if not isinstance(version, str) or not version.strip():
        review.missing.add("job-version")
    for field in ("apiVersion", "kind"):
        review.require(job, field, expected[field], "job-identity")
    for field in ("namespace", "name"):
        review.require(meta, field, expected["metadata"][field], "job-identity")
    owner = _owner(pod["metadata"])
    review.require(owner, "apiVersion", "batch/v1", "job-owner")
    for field in ("name", "uid"):
        review.same(owner, meta, field, "job-owner")
    for record in (meta, spec["template"]["metadata"], pod["metadata"]):
        if not _contains(record.get("annotations"), expected["metadata"]["annotations"]):
            review.blocked.add("draft-digest")
    if (bool(meta.get("deletionTimestamp")) != deleting or spec.get("suspend", False) is not False
            or spec.get("completionMode", "NonIndexed") != "NonIndexed"
            or any(spec.get(k) is not None for k in ("podFailurePolicy", "successPolicy", "backoffLimitPerIndex"))):
        review.blocked.add("job-policy")
    if deleting and (not pair._instant(meta.get("deletionTimestamp"))
                     or "foregroundDeletion" not in meta.get("finalizers", [])):
        review.missing.add("foreground-deletion")
    for key, value in expected["spec"].items():
        if key != "template":
            review.require(spec, key, value, "job-policy")
    for obj, template in ((spec["template"], True), (pod, False)):
        _spec(obj["spec"], expected["spec"]["template"]["spec"], template=template)
    _status(review, job["status"], pod, deleting=deleting)
    return version


def _readings(review, pod, witness, plans, before):
    free = {}
    for row in pod["status"]["containerStatuses"]:
        name = row["name"]
        value = row["state"]["terminated"].get("message")
        if not value:
            review.missing.add(name + "-termination-log")
            continue
        try:
            if not isinstance(value, str) or len(value.encode("utf-8")) > 4096:
                raise ValueError("Invalid termination log")
            data = json.loads(value, object_pairs_hook=_unique)
            record = data.pop("bootstrap")
            expected = dict(schema="sim-platform-gpu-probe-observation.v1", role=name, pod_uid=witness["pod_uid"],
                            exclusive_profile_sha256=before["exclusive_profile_sha256"],
                            peer=next(other for other in plans if other != name),
                            byte_roundtrip=True, admission=False, qualified=False)
            if (set(data) != set(expected) or any(type(data[k]) is not type(v) or data[k] != v
                                                   for k, v in expected.items())
                    or set(record) != {"schema", "cpu_slots", "cpu_quota_slots", "memory_limit_mib", "gpu_devices",
                                       "cuda_visible_uuids", "ephemeral_storage_free_mib", "ephemeral_storage_evidence"}):
                raise ValueError("Unexpected probe identity or bootstrap")
            resources = plans[name][1]
            AttemptProtocol._validate_allocation(resources, record)
            free[name] = pair._device_reading(record, resources, witness["gpu_uuid"], before["vram_mib"]["physical"])
        except (AttemptFenced, KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
            review.blocked.add(name + "-termination-log")
    return free


def _business_projection(profile, probe_spec, plans, budget, readings, review):
    """A probe only holds test bytes. Use its smaller reading once for the entire card."""
    devices = projected_devices(profile, probe_spec, plans)
    required = profile.resources.gpu_memory_mib + budget["reserve"]
    observed = margin = None
    state = "unknown"
    if not review.missing and not review.blocked and readings.keys() == plans.keys():
        observed = min(readings.values())
        margin = min(observed, budget["budget"]) - required
        state = "insufficient" if margin < 0 else "fits-at-sampling"
    return dict(**devices, required_free_mib=required, minimum_observed_mib=observed,
                margin_after_reserve_mib=margin, observed_state=state, admission=False)


def audit(*, records, **options):
    """Snapshots describe observations only. Their hashes cannot authenticate their origin or ordering."""
    draft, (node, plugin, document, initial) = probe._prepare(**options)
    expected, quota, before = draft["job"], draft["trial_quota"], draft["preflight"]
    if expected is None:
        raise ValueError("Preflight did not produce a draft")
    data = pinned(*records)
    cancelled = data["cancelled"]
    if (data["schema"] != "sim-platform-gpu-probe-records.v1" or type(cancelled) is not bool
            or data["node_uid"] != before["node_uid"]
            or any(not isinstance(data[k], str) or not data[k].strip() for k in ("job_uid", "pod_uid"))):
        raise ValueError("Invalid independent bindings")
    witness = dict(namespace=quota["namespace"], pod_uid=data["pod_uid"], job_uid=data["job_uid"],
                   gpu_uuid=pair._physical_card(data["gpu_uuid"]))
    profile = ClusterProfile.from_dict(document)
    plans = pair._plans(profile)
    review = Review(None)
    active, finished, drained = (data[k]["pods"] for k in ("active", "finished", "drained"))
    if len({p["metadata"]["resourceVersion"] for p in (initial, active, finished, drained)}) != 4:
        review.blocked.add("repeated-pod-list")
    versions, instances, observed = [], [], []
    for stage in ("active", "finished", "drained"):
        point = data[stage]
        current = point["node"]
        if (current["apiVersion"] != "v1" or current["metadata"]["uid"] != data["node_uid"]
                or current["metadata"]["name"] != node["metadata"]["name"]):
            raise ValueError("Different node")
        final = stage == "drained"
        try:
            projection = check.inspect_pair(current, plugin, document, options["reserve_vram_mib"],
                                            pod_inventory=drained if final else None, trial_quota=quota,
                                            runtime_class=options.get("runtime_class"))
            if projection["vram_mib"] != before["vram_mib"]:
                review.blocked.add(stage + "-budget")
            if final:
                headroom = projection["request_headroom"]
                review.blocked.update(headroom["blocked_by"])
                review.missing.update(headroom["unknown"])
        except ValueError:
            review.blocked.add(stage + "-node-or-inventory")
            if final:
                check.inspect_pods(current, drained)
        if final:
            break
        done = stage == "finished"
        deleting = done and cancelled
        pod, count = pair._observed_pod(current, point["pods"], witness, done=done, deleting=deleting)
        if count > quota["namespace_pod_limits"].get("count/pods", count):
            review.blocked.add("trial-namespace-pod-objects")
        if any(pod["status"].get(k) for k in ("initContainerStatuses", "ephemeralContainerStatuses",
                                              "resourceClaimStatuses")):
            raise ValueError("Extra container or claim")
        versions.append(_job(review, point["job"], pod, expected, deleting=deleting))
        ids, images, exits = pair._paired_containers(pod, plans, done=done)
        if len(images) != 2:
            review.missing.add("runtime-images")
        instances.append((pod["metadata"]["name"], ids, images))
        observed.append(pod)
    first, last = observed
    if versions[0] == versions[1]:
        review.blocked.add("job-version")
    if instances[0] != instances[1]:
        review.blocked.add("changed-instance")
    windows = pair._device_windows(first, last, active, finished, drained=drained)
    if windows["overlap"] or windows["completed_after_trial"]:
        review.blocked.add("competing-device-use")
    if windows["unknown"] or not windows["trial_window_complete"]:
        review.missing.add("device-windows")
    absent = pair._drain(review, drained, last, (active, finished))
    success = last["status"]["phase"] == "Succeeded" and not any(exits.values())
    if last["status"]["phase"] == "Succeeded" and not success:
        review.blocked.add("inconsistent-exits")
    if not cancelled and not success:
        review.blocked.add("unsuccessful-probe")
    readings = _readings(review, last, witness, plans, before) if success and not cancelled else {}
    return dict(
        schema="sim-platform-gpu-probe-audit.v1", **review.report(),
        input_sha256={**draft["input_sha256"], "records": records[1]},
        draft_sha256=expected["metadata"]["annotations"]["sim-platform.io/gpu-probe-sha256"],
        profile_sha256=before["exclusive_profile_sha256"], cancelled=cancelled, exit_codes=exits,
        terminal_phase=last["status"]["phase"], device_windows=windows, original_pod_absent=absent,
        byte_roundtrip_reported=len(readings) == 2, observed_free_mib=readings,
        business_projection=_business_projection(profile, expected["spec"]["template"]["spec"], plans,
                                                 before["vram_mib"], readings, review),
        admission=False, approved=False, qualified=False, reuse_authorized=False, submitted=False,
        deployed=False, physical_release_verified=False, network_isolation_verified=False,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    probe.add_inputs(parser)
    parser.add_argument("--records", required=True, nargs=2, metavar=("FILE", "SHA256"))
    try:
        report = audit(**vars(parser.parse_args(argv)))
    except (AttemptFenced, OSError, KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
        parser.error("Cannot verify the pinned probe draft and its observations")
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return int(report["state"] != "matches-observations")


if __name__ == "__main__":
    raise SystemExit(main())
