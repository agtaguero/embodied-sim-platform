"""Compare three pinned GPU trials offline. No submission, device clearance or task qualification."""

import argparse
import json

from local_platform.cluster_execution.artifacts import digest
from scripts.dev import audit_gpu_pair as pair, project_gpu_pair
from scripts.dev.build_staged_image import pinned
from scripts.dev.gpu_pair_records import Review


EXAMPLE = """python -m scripts.dev.audit_gpu_handoff --handoff /private/handoff.json SHA256

Handoff JSON uses P for ["/absolute/file.json", "sha256-of-original-bytes"].
Supply three R entries in completion, cancellation, completion order.
{"schema":"sim-platform-gpu-handoff.v1", "gpu_uuid":"GPU-<full physical UUID>",
 "site":{"plugin":P, "trial_values":P, "priority_class":P,
         "protect_namespace":["control","workers"], "reserve_vram_mib":4096},
 "runs":[R,R,R], "cancel_request":P}

R uses the original project_gpu_pair inputs plus its pre-trial projection pin.
{"node":P, "pod_inventory":P, "profile":P, "envelope":P, "revision":[P,P,P],
 "projection_sha256":"<pre-trial digest>", "records":P}
Use either three exclusive projections or three original shared requests.
For shared requests, each witness uses shared_profile_sha256. The site's
reserve must match all three profiles. For a calibrated pool supply a single
site.calibration pin for all three runs. Check each run's startup margin.
Add "runtime_class":P to R when required. Use the previous drained node and
PodList as the next node and pod_inventory. Keep their full JSON content.

The independent cancel_request JSON must identify the middle trial.
{"schema":"sim-platform-gpu-cancel-request.v1", "attempt_id":"<attempt>",
 "request_sha256":"<request digest>", "job_uid":"<job>", "pod_uid":"<pod>",
 "requested_at":"2026-01-01T00:01:20Z"}
Record the request time separately from the Kubernetes deletion deadline.
Snapshots cannot establish continuous exclusivity, physical release or
native task success.
"""


def _read(plan):
    site, runs = plan["site"], plan["runs"]
    if (set(plan) != {"schema", "gpu_uuid", "site", "runs", "cancel_request"}
            or plan["schema"] != "sim-platform-gpu-handoff.v1"
            or set(site) - {"calibration"} != {"plugin", "trial_values", "priority_class", "protect_namespace",
                                               "reserve_vram_mib"}
            or not isinstance(runs, list) or len(runs) != 3):
        raise ValueError("Expected one trial site and three ordered runs")
    required = {"node", "pod_inventory", "profile", "envelope", "revision", "projection_sha256", "records"}
    pins = [plan["cancel_request"], site["plugin"], site["trial_values"], site["priority_class"]]
    if "calibration" in site:
        pins.append(site["calibration"])
    for run in runs:
        if set(run) - {"runtime_class"} != required or not isinstance(run["revision"], list):
            raise ValueError("Supply the original trial inputs and pre-trial projection digest")
        pins.extend(run[k] for k in run.keys() - {"revision", "projection_sha256"})
        pins.extend(run["revision"])
    if any(not isinstance(p, list) or len(p) != 2 or not all(isinstance(v, str) for v in p) for p in pins):
        raise ValueError("A pin must contain a file path and its original digest")
    return [project_gpu_pair._verified_trial(**site, **run) for run in runs]


def _cancel(review, event, envelope, records, pod):
    witness = records["witness"]
    expected = dict(schema="sim-platform-gpu-cancel-request.v1", attempt_id=envelope["attempt_id"],
                    request_sha256=envelope["request_sha256"], job_uid=witness["job_uid"], pod_uid=witness["pod_uid"])
    if set(event) != expected.keys() | {"requested_at"} or not expected.items() <= event.items():
        review.blocked.add("cancel-binding")
        return
    # Compare with both business roles, excluding initialization and any one-sided shutdown.
    intervals = [pair._interval(row) for row in pod["status"]["containerStatuses"]]
    start, end = max(t[0] for t in intervals), min(t[1] for t in intervals)
    instant = pair._instant(event["requested_at"])
    if not instant or instant in (start, end):
        review.missing.add("cancel-time")
    elif not start < instant < end or any(
        instant > pair._instant(item["metadata"]["deletionTimestamp"]) for item in (records["finished"]["job"], pod)
    ):
        review.blocked.add("cancel-time")


def _other_pods(review, trials):
    """Check all ten PodLists. Only each trial's own two observations may contain that Pod."""
    jobs, pods, points = set(), set(), []
    for _, _, before, obs in trials:
        if not points:
            points.append((None, before))
        uid = obs["witness"]["pod_uid"]
        jobs.add(obs["witness"]["job_uid"])
        pods.add(uid)
        points.extend(((uid, obs["active"]), (uid, obs["finished"]), (None, obs["drained"])))
    versions, snapshots = set(), []
    for expected, point in points:
        inventory = point["pods"]
        version = inventory["metadata"]["resourceVersion"]
        if version in versions:
            review.blocked.add("repeated-pod-list")
        versions.add(version)
        others = []
        for item in inventory["items"]:
            meta = item["metadata"]
            if meta["uid"] == expected:
                continue
            if meta["uid"] in pods or any(owner.get("uid") in jobs for owner in meta.get("ownerReferences", [])):
                review.blocked.add("unexpected-trial-pod")
            others.append(item)
        snapshots.append({"items": others})
    return snapshots


def audit(*, handoff):
    plan = pinned(*handoff)
    card = pair._physical_card(plan["gpu_uuid"]).lower()
    trials = _read(plan)
    cancellation = pinned(*plan["cancel_request"])
    review = Review(None)
    if len({report["schema"] for report, *_ in trials}) != 1:
        review.blocked.add("mixed-request-modes")
    others = _other_pods(review, trials)
    runs, identities, containers = [], set(), set()
    previous_end = previous_drain = None
    for index, (report, envelope, before, obs) in enumerate(trials):
        witness = obs["witness"]
        if witness["gpu_uuid"].lower() != card:
            review.blocked.add("physical-device")
        if index and digest(before) != previous_drain:
            review.blocked.add("unlinked-drain")
        previous_drain = digest({k: obs["drained"][k] for k in ("node", "pods")})
        first, last = (next(p for p in point["pods"]["items"] if p["metadata"]["uid"] == witness["pod_uid"])
                       for point in (obs["active"], obs["finished"]))
        for identity in (("run", envelope["scope"], envelope["run_id"]), ("attempt", envelope["attempt_id"]),
                         ("uid", witness["job_uid"]), ("uid", witness["pod_uid"])):
            if identity in identities:
                review.blocked.add("reused-identity")
            identities.add(identity)
        for row in last["status"]["containerStatuses"]:
            if row["containerID"] in containers:
                review.blocked.add("reused-container")
            containers.add(row["containerID"])

        if report["cancelled"] != (index == 1):
            review.blocked.add("scenario-order")
        elif index == 1:
            _cancel(review, cancellation, envelope, obs, last)
        elif report["terminal_phase"] != "Succeeded" or any(report["exit_codes"].values()):
            review.blocked.add("unsuccessful-pod")

        # The CPU initializer also occupies the Pod's two requested shares.
        start, end, _ = pair._running_window(first, last)
        if index and start == previous_end:
            review.missing.add("handoff-time")
        elif index and start < previous_end:
            review.blocked.add("overlapping-or-reversed-runs")
        previous_end = end
        # A completed competitor in another trial's samples can overlap this one.
        history = pair._device_windows(first, last, *others)
        if history["overlap"]:
            review.blocked.add("competing-device-use")
        if history["unknown"]:
            review.missing.add("device-windows")
        runs.append({"handler": envelope["handler"], "projection_sha256": report["projection_sha256"],
                     "records_sha256": report["records_sha256"], "cancelled": report["cancelled"],
                     "terminal_phase": report["terminal_phase"], "exit_codes": report["exit_codes"]})
        if "shared_profile_sha256" in report:
            runs[-1].update(shared_profile_sha256=report["shared_profile_sha256"], startup=report["startup"])
            if "calibration" in report["inputs"]:
                runs[-1]["calibration_sha256"] = report["inputs"]["calibration"]
            if report["observations"] == "blocked":
                review.blocked.add(report["startup"]["state"])

    return dict(schema="sim-platform-gpu-handoff-audit.v1", **review.report(), handoff_sha256=handoff[1], runs=runs,
                admission=False, submitted=False, deployed=False, qualified=False, reuse_authorized=False,
                approved=False, object_bytes_verified=False,
                physical_release_verified=False, continuous_exclusion_verified=False, native_success_verified=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, epilog=EXAMPLE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--handoff", required=True, nargs=2, metavar=("FILE", "SHA256"))
    try:
        report = audit(**vars(parser.parse_args(argv)))
    except (OSError, LookupError, TypeError, AttributeError, ValueError, ArithmeticError, RuntimeError):
        parser.error("Cannot verify the pinned handoff, cancellation and three trial records")
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return int(report["state"] != "matches-observations")


if __name__ == "__main__":
    raise SystemExit(main())
