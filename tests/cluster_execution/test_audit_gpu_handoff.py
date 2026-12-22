"""Three synthetic, independently pinned trials. No device, cluster, object service or admission."""

from copy import deepcopy
import json

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.models import document_digest
from scripts.dev import audit_gpu_handoff as handoff, project_gpu_pair as projection
from scripts.dev.build_staged_image import pinned
from tests.cluster_execution import test_gpu_pair_preflight as preflight, test_project_gpu_pair as samples
from tests.cluster_execution.test_paired_gpu_dispatch import shared


candidate = samples.candidate
pair_run = samples.pair_run
trial = samples.trial
inputs = samples.inputs
shared_inputs = samples.shared_inputs
observed = samples.observed
pin = samples.pin
stamp = samples.records.stamp


def _capture(observed, job, index):
    data = samples.capture(deepcopy(observed), job)
    job_uid, pod_uid = f"private-job-{index}", f"private-pod-{index}"
    data["witness"].update(job_uid=job_uid, pod_uid=pod_uid)
    offset = 20 * index
    for phase in ("active", "finished", "drained"):
        point = data[phase]
        point["node"]["apiVersion"] = "v1"
        point["pods"]["metadata"]["resourceVersion"] = f"{index}-{phase}"
        if phase == "drained":
            continue
        point["job"]["metadata"].update(uid=job_uid, resourceVersion=f"job-{index}-{phase}")
        pod, = point["pods"]["items"]
        pod["metadata"].update(uid=pod_uid, name=f"trial-{index}")
        pod["metadata"]["ownerReferences"][0]["uid"] = job_uid
        status = pod["status"]
        status["initContainerStatuses"] = [samples.records.terminated("stage-inputs", offset + 2, offset + 4)]
        for row in status["containerStatuses"]:
            row["containerID"] = f"containerd://private-{index}-{row['name']}"
            worker = row["name"] == "worker"
            start = stamp(offset + (5 if worker else 6))
            if phase == "active":
                row["state"]["running"]["startedAt"] = start
            else:
                row["state"]["terminated"].update(containerID=row["containerID"], startedAt=start,
                                                  finishedAt=stamp(offset + (17 if worker else 15)))
    if index == 1:
        data["cancelled"] = True
        last = data["finished"]
        last["job"]["metadata"]["deletionTimestamp"] = stamp(32)
        last["job"]["metadata"]["finalizers"].append("foregroundDeletion")
        last["job"]["status"] = {"active": 1}
        pod, = last["pods"]["items"]
        pod["metadata"]["deletionTimestamp"] = stamp(37)
        pod["status"]["phase"] = "Failed"
        pod["status"]["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 143
    return data


def example(root, observed, inputs, *, adapter="octo-simpler", middle="service.native", reuse=None, replica=False,
            calibrate=False):
    """Build a complete CLI example with synthetic data, including the shared drain samples."""
    opts, base, revisions = samples.prepare(root, observed, inputs, adapter, replica=replica)
    if calibrate:
        opts["calibration"] = pin(root, "calibration", samples.calibration(inputs))
    site = {k: v for k, v in opts.items() if k not in {"profile", "pod_inventory", "node"}}
    plan = dict(schema="sim-platform-gpu-handoff.v1", gpu_uuid=observed[4]["gpu_uuid"], site=site, runs=[])
    for index in range(3):
        env = pinned(*base)
        env.update(run_id=f"private-run-{index}", attempt_id=f"attempt-{index:032x}", fencing_token=index + 1)
        if index == 1:
            env["handler"] = middle
        if index == 2 and reuse:
            env[reuse] = pinned(*plan["runs"][0]["envelope"])[reuse]
        env["request_sha256"] = document_digest({k: v for k, v in env.items()
                                                 if k not in {"schema", "attempt_id", "request_sha256", "fencing_token"}})
        envelope = pin(root, f"private-envelope-{index}", env)
        report, job, _, _ = projection._project(envelope, revisions, opts)
        data = _capture(observed, job, index)
        run = dict(node=opts["node"], pod_inventory=opts["pod_inventory"], profile=opts["profile"],
                   envelope=envelope, revision=revisions, projection_sha256=report["projection_sha256"],
                   records=pin(root, f"private-records-{index}", data))
        plan["runs"].append(run)
        if index == 1:
            plan["cancel_request"] = pin(root, "private-cancel", dict(
                schema="sim-platform-gpu-cancel-request.v1", requested_at=stamp(29), attempt_id=env["attempt_id"],
                request_sha256=env["request_sha256"], job_uid=data["witness"]["job_uid"], pod_uid=data["witness"]["pod_uid"]))
        if index < 2:
            opts["node"] = pin(root, f"node-{index+1}", data["drained"]["node"])
            opts["pod_inventory"] = pin(root, f"inventory-{index+1}", data["drained"]["pods"])
    return plan


@pytest.fixture
def plan(tmp_path, observed, inputs):
    return example(tmp_path, observed, inputs)


@pytest.mark.parametrize("adapter,middle,replica", [
    ("octo-simpler", "service.native", False), ("pi05-robotwin", "service.native_preflight", False),
    ("pi05-robocasa", "service.native", True),
])
def test_handoff_keeps_all_permissions_closed(tmp_path, observed, inputs, capsys, adapter, middle, replica):
    data = example(tmp_path, observed, inputs, adapter=adapter, middle=middle, replica=replica)
    source = pin(tmp_path, "handoff.json", data)
    assert handoff.main(["--handoff", *source]) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["state"] == "matches-observations" and result["handoff_sha256"] == source[1]
    assert [r["terminal_phase"] for r in result["runs"]] == ["Succeeded", "Failed", "Succeeded"]
    assert [r["cancelled"] for r in result["runs"]] == [False, True, False]
    assert [r["handler"] for r in result["runs"]] == ["service.native", middle, "service.native"]
    assert 143 in result["runs"][1]["exit_codes"].values()
    assert [r["records_sha256"] for r in result["runs"]] == [run["records"][1] for run in data["runs"]]
    assert all(result[k] is False for k in ("qualified", "submitted", "admission", "reuse_authorized", "deployed",
                                            "continuous_exclusion_verified", "physical_release_verified",
                                            "native_success_verified", "approved", "object_bytes_verified"))
    assert not output.err and all(v not in output.out for v in ("private-", "containerd://", data["gpu_uuid"],
                                                               "node-uid", str(tmp_path)))


@pytest.mark.parametrize("free", [20480, 20479, 12288])
def test_shared_handoff_checks_every_start_including_the_cancelled_pair(
        tmp_path, observed, shared_inputs, free, capsys):
    plan = example(tmp_path, observed, shared_inputs, adapter="pi05-robotwin", middle="service.native_preflight")
    middle = plan["runs"][1]
    data = pinned(*middle["records"])
    data["witness"]["evidence"]["policy"]["gpu_devices"][0]["memory_free_mib"] = free
    middle["records"] = pin(tmp_path, "private-cancelled", data)
    assert handoff.main(["--handoff", *pin(tmp_path, "handoff", plan)]) == int(free < 20480)
    text = capsys.readouterr().out
    report = json.loads(text)
    assert report["blocked_by"] == (["insufficient-vram"] if free < 20480 else [])
    assert [r["startup"]["margin_after_reserve_mib"] for r in report["runs"]] == [0, free - 20480, 0]
    assert {r["shared_profile_sha256"] for r in report["runs"]} == {data["witness"]["shared_profile_sha256"]}
    assert report["runs"][1]["cancelled"] and 143 in report["runs"][1]["exit_codes"].values()
    assert not any(report[k] for k in ("qualified", "admission", "reuse_authorized", "physical_release_verified"))
    assert all(value not in text for value in ("private-", "containerd://", plan["gpu_uuid"], str(tmp_path)))


def test_calibrated_handoff_pins_one_pool_across_cancel_and_reuse(tmp_path, observed, shared_inputs):
    plan = example(tmp_path, observed, shared_inputs, calibrate=True)
    review = handoff.audit(handoff=pin(tmp_path, "plan", plan))
    assert review["state"] == "matches-observations"
    assert [run["calibration_sha256"] for run in review["runs"]] == [plan["site"]["calibration"][1]] * 3
    del plan["site"]["calibration"]
    with pytest.raises(ValueError, match="projection pin"):
        handoff.audit(handoff=pin(tmp_path, "no-pool", plan))


def test_mixed_handoff_rejects_individually_valid_projections_and_shared_jobs(plan, observed, tmp_path):
    # Both configurations can coexist at the same site. Pin them both, then
    # replace only the third run with an independently rendered shared Job.
    site = plan["site"]
    values = pinned(*site["trial_values"])
    last = plan["runs"][2]
    document = dict(shared(pinned(*last["profile"])), id="octo-shared")
    values["clusterConfiguration"]["profiles"].append(document)
    site["trial_values"] = pin(tmp_path, "mixed-site", values)
    last["profile"] = pin(tmp_path, "shared-profile", document)
    profile = ClusterProfile.from_dict(document)
    env = dict(pinned(*last["envelope"]), profile_id=profile.id,
               profile_sha256=profile.sha256, profile_snapshot=profile.snapshot())
    env["request_sha256"] = document_digest({k: v for k, v in env.items()
                                             if k not in {"schema", "request_sha256", "attempt_id", "fencing_token"}})
    last["envelope"] = pin(tmp_path, "shared-envelope", env)
    for run in plan["runs"]:
        opts = {**site, **{key: run[key] for key in ("profile", "node", "pod_inventory")}}
        report, job, _, _ = projection._project(run["envelope"], run["revision"], opts)
        run["projection_sha256"] = report["projection_sha256"]
        if run is last:
            data = _capture(observed, job, 2)
            witness = data["witness"]
            witness.pop("exclusive_profile_sha256")
            witness["shared_profile_sha256"] = profile.sha256
            witness["evidence"]["simulator"]["gpu_devices"][0]["memory_free_mib"] = 20480
            run["records"] = pin(tmp_path, "shared-final", data)
        assert projection.check(**site, **run)["observations"] == "matches-frozen-request"
    result = handoff.audit(handoff=pin(tmp_path, "handoff", plan))
    assert result["blocked_by"] == ["mixed-request-modes"]


@pytest.mark.parametrize("fault", ["missing-run", "missing-record", "missing-pin", "bad-pin", "tamper",
                                   "swapped-records", "wrong-projection", "missing-cancel", "changed-revision",
                                   "incomplete-exit", "wrong-plan-digest"])
def test_recheck_originals_or_reject_without_leaking_input(plan, tmp_path, capsys, fault):
    runs = plan["runs"]
    if fault == "missing-run":
        runs.pop()
    elif fault == "missing-record":
        runs[1].pop("records")
    elif fault == "missing-pin":
        runs[1].pop("projection_sha256")
    elif fault == "bad-pin":
        runs[1]["runtime_class"] = []
    elif fault == "tamper":
        pin(tmp_path, "private-records-1", {"private": "private-alternate"})
    elif fault == "swapped-records":
        runs[0]["records"], runs[2]["records"] = runs[2]["records"], runs[0]["records"]
    elif fault == "wrong-projection":
        runs[2]["projection_sha256"] = runs[0]["projection_sha256"]
    elif fault == "missing-cancel":
        plan.pop("cancel_request")
    elif fault == "changed-revision":
        pin(tmp_path, "revision-1", {"private": "private-alternate"})
    elif fault == "incomplete-exit":
        data = pinned(*runs[1]["records"])
        data["finished"]["pods"]["items"][0]["status"]["containerStatuses"].pop()
        runs[1]["records"] = pin(tmp_path, "private-short", data)
    path, checksum = pin(tmp_path, "handoff.json", plan)
    with pytest.raises(SystemExit) as err:
        handoff.main(["--handoff", path, "0" * 64 if fault == "wrong-plan-digest" else checksum])
    output = capsys.readouterr()
    assert err.value.code == 2 and not output.out
    assert all(v not in output.err for v in ("private-", str(tmp_path), plan["gpu_uuid"]))


def test_scenario_order_and_expected_card_are_bound_independently(plan, tmp_path):
    plan["gpu_uuid"] = "GPU-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    plan["runs"][0], plan["runs"][1] = plan["runs"][1], plan["runs"][0]
    result = handoff.audit(handoff=pin(tmp_path, "handoff", plan))
    assert {"scenario-order", "physical-device", "unlinked-drain"} <= set(result["blocked_by"])


@pytest.mark.parametrize("field", ["run_id", "attempt_id"])
def test_new_pod_does_not_turn_a_replayed_request_into_a_new_task(tmp_path, observed, inputs, field):
    data = example(tmp_path, observed, inputs, reuse=field)
    assert "reused-identity" in handoff.audit(handoff=pin(tmp_path, "handoff", data))["blocked_by"]


@pytest.mark.parametrize("fault,reason", [
    ("early-init", "overlapping-or-reversed-runs"), ("equal", "handoff-time"),
    ("other-use", "competing-device-use"), ("uncertain", "device-windows"),
    ("wrong-card", "physical-device"), ("job", "reused-identity"), ("pod", "reused-identity"),
    ("instance", "reused-container"), ("same-version", "repeated-pod-list"),
    ("splice-node", "unlinked-drain"), ("splice-pods", "unlinked-drain"),
    ("retained", "unexpected-trial-pod"), ("retry", "unexpected-trial-pod"), ("failed", "unsuccessful-pod"),
])
def test_three_valid_individual_trials_can_disagree_on_the_handoff(plan, tmp_path, fault, reason):
    first, middle, last = plan["runs"]
    prior = pinned(*first["records"])
    run = middle if fault.startswith("splice-") else last
    data = pinned(*run["records"])
    for phase in ("active", "finished"):
        point = data[phase]
        pod, = point["pods"]["items"]
        if fault in {"early-init", "equal"}:
            init, = pod["status"]["initContainerStatuses"]
            init["state"]["terminated"]["startedAt"] = stamp(36 if fault == "early-init" else 37)
        elif fault == "job":
            uid = data["witness"]["job_uid"] = prior["witness"]["job_uid"]
            point["job"]["metadata"]["uid"] = pod["metadata"]["ownerReferences"][0]["uid"] = uid
        elif fault == "pod":
            pod["metadata"]["uid"] = data["witness"]["pod_uid"] = prior["witness"]["pod_uid"]
        elif fault == "instance":
            row = next(c for c in pod["status"]["containerStatuses"] if c["name"] == "worker")
            row["containerID"] = "containerd://private-0-worker"
            if phase == "finished":
                row["state"]["terminated"]["containerID"] = row["containerID"]
    if fault == "wrong-card":
        witness = data["witness"]
        card = witness["gpu_uuid"] = "GPU-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        evidence = witness["evidence"]
        for side in (evidence, evidence["simulator"]):
            side["gpu_devices"][0]["uuid"] = card
            side["cuda_visible_uuids"] = [card]
    elif fault == "same-version":
        data["active"]["pods"]["metadata"]["resourceVersion"] = prior["active"]["pods"]["metadata"]["resourceVersion"]
    elif fault.startswith("splice-"):
        data["drained"][fault.removeprefix("splice-")]["metadata"]["annotations"] = {"sample": "different"}
    elif fault in {"retained", "retry"}:
        other = preflight.cpu_pod("other", host="unrelated", namespace="other")
        if fault == "retained":
            other["metadata"]["uid"] = prior["witness"]["pod_uid"]
        else:
            other["metadata"]["ownerReferences"] = [{"kind": "Job", "uid": prior["witness"]["job_uid"]}]
        data["finished"]["pods"]["items"].append(other)
    elif fault == "failed":
        data["finished"]["job"]["status"] = {"failed": 1, "conditions": [{"type": "Failed", "status": "True"}]}
        status = data["finished"]["pods"]["items"][0]["status"]
        status["phase"] = "Failed"
        status["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 1
    elif fault in {"other-use", "uncertain"}:
        # Seen only in the third round. It conflicts with the very first one.
        other = samples.records.competitor(8, 12) if fault == "other-use" else samples.records.competitor(1, 2)
        data["finished"]["pods"]["items"].append(other)
    run["records"] = pin(tmp_path, "modified", data)
    assert projection.check(**plan["site"], **run)["observations"] == "matches-frozen-request"
    output = handoff.audit(handoff=pin(tmp_path, "handoff", plan))
    if fault in {"equal", "uncertain"}:
        assert output["state"] == "insufficient-evidence" and reason in output["missing"]
    else:
        assert output["state"] == "blocked" and reason in output["blocked_by"]


def test_non_overlapping_history_does_not_block_a_handoff(plan, tmp_path):
    run = plan["runs"][2]
    data = pinned(*run["records"])
    data["finished"]["pods"]["items"].append(samples.records.competitor(0, 1))
    run["records"] = pin(tmp_path, "earlier", data)
    assert handoff.audit(handoff=pin(tmp_path, "handoff", plan))["state"] == "matches-observations"


@pytest.mark.parametrize("field,value", [
    ("requested_at", stamp(25)), ("requested_at", stamp(26)), ("requested_at", stamp(34)),
    ("requested_at", stamp(36)), ("requested_at", None), ("attempt_id", "private-other"),
    ("job_uid", "private-job-0"), ("pod_uid", "private-pod-2"), ("request_sha256", "0" * 64),
])
def test_cancellation_must_target_both_running_roles(plan, tmp_path, capsys, field, value):
    event = pinned(*plan["cancel_request"])
    event[field] = value
    plan["cancel_request"] = pin(tmp_path, "changed-cancel", event)
    assert handoff.main(["--handoff", *pin(tmp_path, "handoff", plan)]) == 1
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert not output.err and "private-" not in output.out
    if field == "requested_at":
        assert "cancel-time" in report["missing"] + report["blocked_by"]
    else:
        assert "cancel-binding" in report["blocked_by"]
