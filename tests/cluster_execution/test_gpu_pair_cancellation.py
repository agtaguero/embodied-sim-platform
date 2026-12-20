"""Replay foreground deletion using in-memory observations only."""

from contextlib import closing
from copy import deepcopy
import json
import sys

import pytest

from local_platform.cluster_execution import AttemptStore, ClusterExecutor
from local_platform.cluster_execution.models import AttemptFenced
from scripts.dev import audit_gpu_pair as audit, check_gpu_pair as check
from tests.cluster_execution import test_executor as cluster, test_gpu_pair_observations as records


candidate = records.candidate
pair_run = records.pair_run
trial = records.trial
observed = records.observed
qualified_records = records.qualified_records
rig = cluster.rig


def cancellation(qualified, *, adapter="octo-simpler"):
    observed, site = qualified
    records.select_pair(observed, adapter)
    jobs = records.job_observations(observed)
    last = jobs["finished_job"]
    last["metadata"]["deletionTimestamp"] = records.stamp(24)
    last["metadata"]["finalizers"].append("foregroundDeletion")
    # A foreground DELETE need not publish a final Job condition or settle the counters.
    last["status"] = {"active": 1}
    pod = observed[-1]["items"][0]
    pod["metadata"]["deletionTimestamp"] = records.stamp(30)
    pod["status"]["phase"] = "Failed"
    pod["status"]["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 143
    drained = records.samples.inventory()
    drained["metadata"]["resourceVersion"] = "drain"
    return observed, dict(**site, **jobs, cancelled=True, drained_node=deepcopy(observed[0]), drained_pods=drained)


@pytest.mark.parametrize("adapter,peer", [("octo-simpler", "simulator"), ("pi05-robodojo", "policy")])
def test_cancelled_pair_must_exit_before_a_fresh_request_can_fit(qualified_records, adapter, peer):
    args, opts = cancellation(qualified_records, adapter=adapter)
    before = deepcopy((args, opts))
    quota = check.inspect_trial_quota(args[2], opts["trial_values"], opts["priority_class"], opts["protected_namespaces"])
    for snapshot in (args[5], args[7], opts["drained_pods"]):
        preview = check.inspect_pair(*args[:4], pod_inventory=snapshot, trial_quota=quota)
        held = snapshot is not opts["drained_pods"]
        assert preview["occupancy"]["bound_blockers"] == int(held)
        assert preview["request_headroom"]["state"] == ("blocked" if held else "fits-snapshot-requests")
        assert not preview["admission"]
    with pytest.raises(ValueError, match="occupancy"):
        audit.audit(*args)  # Ordinary observations still reject a deleting Pod.
    result = audit.audit(*args, **opts)
    assert result["exit_codes"] == {"worker": 0, peer: 143}
    assert result["cancellation"]["state"] == "matches-observations"
    assert result["cancellation"]["original_pod_absent"] is True
    assert result["cancellation"]["request_headroom"] == "fits-snapshot-requests"
    assert not result["admission"] and not result["reuse_authorized"]
    assert before == (args, opts)


@pytest.mark.parametrize("fault", ["missing", "lost", "partial", "running", "another-instance", "unknown"])
def test_empty_inventory_cannot_replace_the_two_exit_records(qualified_records, fault):
    args, opts = cancellation(qualified_records)
    pod = args[7]["items"][0]
    rows = pod["status"]["containerStatuses"]
    if fault == "missing":
        args[7]["items"].clear()
    elif fault == "lost":
        pod["status"]["reason"] = "NodeLost"
    elif fault == "partial":
        rows.pop()
    elif fault == "running":
        rows[0]["state"] = {"running": {}}
    elif fault == "another-instance":
        rows[0]["containerID"] = "different"
    else:
        rows[0]["state"]["terminated"]["reason"] = "ContainerStatusUnknown"
    with pytest.raises(ValueError):
        audit.audit(*args, **opts)


@pytest.mark.parametrize("fault", [
    "no-node", "no-list", "no-job", "no-delete", "no-foreground", "early-delete", "duplicate", "active",
    "lost", "replacement", "new-owner", "retained", "unchanged", "paginates", "fresh-use", "unassigned",
    "new-exit", "overlap", "wrong-node", "reused-name", "uid-change", "unavailable-at-exit",
    "running-deletion", "invalid-job", "clock", "wrong-exit", "uncertain-exit", "pod-identity",
])
def test_exit_is_retained_without_inventing_a_clean_drain(qualified_records, fault):
    args, opts = cancellation(qualified_records)
    drained = opts["drained_pods"]
    job = opts["finished_job"]
    if fault.startswith("no-"):
        if fault == "no-delete":
            job["metadata"].pop("deletionTimestamp")
        elif fault == "no-foreground":
            job["metadata"]["finalizers"].remove("foregroundDeletion")
        else:
            opts.pop({"no-node": "drained_node", "no-list": "drained_pods", "no-job": "finished_job"}[fault])
    elif fault == "early-delete":
        opts["active_job"]["metadata"]["deletionTimestamp"] = records.stamp(4)
    elif fault == "invalid-job":
        job["metadata"] = None
    elif fault == "clock":
        job["metadata"]["deletionTimestamp"] = "unknown"
    elif fault == "wrong-exit":
        job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
    elif fault == "uncertain-exit":
        args[7]["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"].pop("startedAt")
    elif fault == "unavailable-at-exit":
        args[6]["status"]["conditions"][0]["status"] = "False"
    elif fault in {"active", "duplicate"}:
        job["status"] = {"active": 2} if fault == "active" else {"failed": 1, "succeeded": 1}
    elif fault == "lost":
        opts["drained_node"]["status"]["conditions"][0]["status"] = "Unknown"
    elif fault in {"replacement", "new-owner", "retained", "reused-name"}:
        prior = deepcopy(args[7]["items"][0])
        prior["metadata"].pop("deletionTimestamp")
        if fault != "retained":
            prior["metadata"]["uid"] = "new"
        if fault != "reused-name":
            prior["metadata"]["name"] = "other"
        if fault in {"new-owner", "reused-name"}:
            prior["metadata"]["ownerReferences"][0]["uid"] = "another"
        prior["spec"]["nodeName"] = "different"
        drained["items"].append(prior)
    elif fault == "unchanged":
        drained["metadata"]["resourceVersion"] = args[5]["metadata"]["resourceVersion"]
    elif fault == "paginates":
        drained["metadata"]["continue"] = "another"
    elif fault in {"fresh-use", "unassigned", "running-deletion"}:
        other = records.samples.pod("second", namespace="elsewhere", host="" if fault == "unassigned" else "workstation")
        if fault == "running-deletion":
            other["metadata"]["deletionTimestamp"] = records.stamp(40)
        drained["items"].append(other)
    elif fault == "pod-identity":
        # A replacement can already be gone again by the time of the drain sample.
        args[7]["items"].append(records.competitor(1, 5, namespace="validation", host="other"))
    elif fault in {"new-exit", "overlap"}:
        drained["items"].append(records.competitor(31 if fault == "new-exit" else 20, 35))
    elif fault == "wrong-node":
        opts["drained_node"]["metadata"]["name"] = "other"
    else:
        opts["drained_node"]["metadata"]["uid"] = "other"
    result = audit.audit(*args, **opts)
    assert result["exit_codes"] == {"worker": 0, "simulator": 143}
    replay = result["cancellation"]
    assert replay["state"] == ("insufficient-evidence" if fault in {
        "no-node", "no-list", "no-job", "no-foreground", "unassigned", "uncertain-exit"} else "blocked")
    if fault == "retained":
        assert replay["original_pod_absent"] is False
    elif fault in {"wrong-node", "uid-change", "no-list", "no-node", "unchanged", "paginates", "lost"}:
        assert replay["original_pod_absent"] is None and replay["request_headroom"] == "unknown"
    if fault == "new-exit":
        assert result["device_windows"]["completed_after_trial"] == 1
    assert not result["admission"] and not result["reuse_authorized"]


def test_cancellation_cli_keeps_unrelated_nodes_and_prior_history_separate(qualified_records, tmp_path, monkeypatch, capsys):
    args, opts = cancellation(qualified_records)
    for snapshot in (args[5], args[7], opts["drained_pods"]):
        snapshot["items"].append(records.competitor(1, 5))
    opts["drained_pods"]["items"].append(records.samples.pod("allowed", host="other", namespace="elsewhere"))
    keys = ["node", "plugin", "profile", "witness", "active_pods", "final_node", "finished_pods"]
    data = dict(zip(keys, (*args[:3], *args[4:]), strict=True))
    argv = ["audit", "--reserve-vram-mib", "4096", "--cancelled", "--protect-namespace",
            opts.pop("protected_namespaces")[0]]
    opts.pop("cancelled")
    for key, value in {**data, **opts}.items():
        path = tmp_path / key
        path.write_text(json.dumps(value))
        argv.extend(["--" + key.replace("_", "-"), str(path)])
    monkeypatch.setattr(sys, "argv", argv)
    audit.main()
    text = capsys.readouterr().out
    assert json.loads(text)["cancellation"]["state"] == "matches-observations"
    assert not any(value in text for value in ("containerd://", "trial-job", "validation-pair", args[4]["gpu_uuid"]))


def test_exclusive_control_restarts_before_reassignment(rig, tmp_path):
    """Control experiment with one supported exclusive GPU, mock Kubernetes and the real SQLite ledger."""
    first, job, pod, gpu = cluster.gpu_submission(rig)
    assert cluster.start(rig, first, pod, gpu)[0]["accepted"]
    key = first["attempt_id"]
    assert rig.executor.cancel(key)["state"] == "cancelling"
    pod["metadata"]["deletionTimestamp"] = job["metadata"]["deletionTimestamp"]
    other = rig.executor.submit("tests", "second", handler="cpu.probe", payload={}, profile_id=rig.profile.id)
    contender = rig.kube.pod(rig.kube.objects["jobs"][other["job_name"]], name="next-worker")

    def held():
        with pytest.raises(AttemptFenced, match="GPU reservation"):
            cluster.start(rig, other, contender, gpu)
        assert rig.store.get(other["attempt_id"])["pod_uid"] is None

    held()
    pod["status"] = {"phase": "Failed", "containerStatuses": [
        {"name": "worker", "state": {"terminated": {"exitCode": 143}}}]}
    assert not rig.executor.reconcile(key)["cleanup_complete"]
    held()
    rig.store.close()
    with closing(AttemptStore(tmp_path)) as recovered:
        rig.store = recovered
        rig.executor = ClusterExecutor(recovered, rig.client, rig.config)
        held()
        del rig.kube.objects["pods"][pod["metadata"]["name"]]
        assert not rig.executor.reconcile(key)["cleanup_complete"]
        held()
        job["metadata"]["finalizers"].remove("foregroundDeletion")
        assert rig.executor.reconcile(key)["cleanup_complete"]
        assert cluster.start(rig, other, contender, gpu)[0]["accepted"]
