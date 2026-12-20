"""Recorded Pod histories and projected requests, without a device or cluster client."""

from copy import deepcopy
import json
import sys

import pytest

from scripts.dev import audit_gpu_pair as audit, check_gpu_pair as preflight
from tests.cluster_execution import test_gpu_pair_preflight as samples

candidate = samples.candidate
pair_run = samples.pair_run
trial = samples.trial


def stamp(second):
    return f"2026-01-01T00:00:{second:02}Z"


def terminated(name, start, end):
    return {"name": name, "restartCount": 0, "state": {"terminated": {
        "startedAt": stamp(start), "finishedAt": stamp(end), "exitCode": 0,
    }}}


@pytest.fixture
def observed(pair_run):
    first, last = (snapshot["items"][0]["status"] for snapshot in (pair_run[5], pair_run[7]))
    for snapshot in (first, last):
        snapshot["initContainerStatuses"] = [terminated("stage-inputs", 7, 9)]
    for row in first["containerStatuses"]:
        row["state"]["running"]["startedAt"] = stamp(10)
    for row in last["containerStatuses"]:
        row["state"]["terminated"].update(startedAt=stamp(10), finishedAt=stamp(30))
    return pair_run


def competitor(start, end, *, namespace="someone-else", host="workstation"):
    other = samples.pod("other", namespace=namespace, host=host, phase="Succeeded")
    other["spec"]["containers"].pop()
    other["status"]["containerStatuses"] = [terminated("primary", start, end)]
    return other


@pytest.mark.parametrize("which", [5, 7, "both"])
@pytest.mark.parametrize("namespace", ["validation", "someone-else"])
@pytest.mark.parametrize("window", [(13, 21), (6, 8), (5, 35), (28, 35)])
def test_completed_competing_requests_cannot_disappear_from_the_trial(observed, which, namespace, window):
    for index in ((5, 7) if which == "both" else (which,)):
        observed[index]["items"].append(competitor(*window, namespace=namespace))
    before = deepcopy(observed)
    result = audit.audit(*observed)
    history = result["device_windows"]
    assert history["state"] == "overlap-observed" and history["overlap"] == 1
    assert history["completed_others"] == 1 and history["unknown"] == 0
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert observed == before and not result["admission"] and not result["reuse_authorized"]
    assert "someone-else" not in json.dumps(result)


@pytest.mark.parametrize("fault", ["different-node", "cpu-only", "before", "after"])
def test_only_same_node_device_intervals_contribute(observed, fault):
    other = competitor(*{"before": (1, 5), "after": (31, 34)}.get(fault, (13, 21)))
    if fault == "different-node":
        other["spec"]["nodeName"] = "elsewhere"
    if fault == "cpu-only":
        other["spec"]["containers"][0].pop("resources")
    observed[-1]["items"].append(other)
    history = audit.audit(*observed)["device_windows"]
    assert history["state"] == "no-overlap-in-snapshots"
    assert history["completed_others"] == int(fault in {"before", "after"})


@pytest.mark.parametrize("fault", [
    "missing", "malformed", "reversed", "restart", "unassigned", "missing-init", "changed", "boundary",
])
def test_partial_or_impossible_history_never_proves_separation(observed, fault):
    other = competitor(32, 35)
    row = other["status"]["containerStatuses"][0]
    end = row["state"]["terminated"]
    if fault == "missing":
        end.pop("startedAt")
    elif fault == "malformed":
        end["finishedAt"] = "local time"
    elif fault == "reversed":
        end["startedAt"] = stamp(41)
    elif fault == "restart":
        row["restartCount"] = 1
    elif fault == "unassigned":
        other["spec"]["nodeName"] = ""
    elif fault == "missing-init":
        observed[-1]["items"][0]["status"]["initContainerStatuses"][0]["state"]["terminated"].pop("startedAt")
    elif fault == "changed":
        observed[5]["items"].append(competitor(33, 35))
    else:
        end["startedAt"] = stamp(30)
    observed[-1]["items"].append(other)
    history = audit.audit(*observed)["device_windows"]
    assert history["state"] == "insufficient-evidence"
    assert history["unknown"] == 1


def test_recorded_overlap_wins_over_a_missing_init_timestamp_or_restarts(observed):
    other = competitor(12, 18)
    other["status"]["containerStatuses"][0]["restartCount"] = 1
    observed[5]["items"].append(other)
    observed[-1]["items"][0]["status"]["initContainerStatuses"][0]["state"]["terminated"].pop("startedAt")
    history = audit.audit(*observed)["device_windows"]
    assert history["state"] == "overlap-observed" and history["overlap"] == 1


def test_comparisons_keep_nanoseconds_and_timezone(observed):
    other = competitor(30, 39)
    record = other["status"]["containerStatuses"][0]["state"]["terminated"]
    record["startedAt"] = "2026-01-01T08:00:30.000000001+08:00"
    observed[-1]["items"].append(other)
    assert audit.audit(*observed)["device_windows"]["state"] == "no-overlap-in-snapshots"
    record["startedAt"] = "2026-01-01T08:00:29.999999999+08:00"
    assert audit.audit(*observed)["device_windows"]["state"] == "overlap-observed"


def test_initializer_and_last_status_can_be_the_only_visible_device_request(observed):
    other = competitor(31, 38)
    item = other["spec"]["containers"][0]
    item.pop("resources")
    other["spec"]["initContainers"] = [{"name": "init"}]
    stage = terminated("init", 18, 23)
    stage["allocatedResources"] = {preflight.SHARED: "1"}
    other["status"]["initContainerStatuses"] = [stage]
    observed[-1]["items"].append(other)
    assert audit.audit(*observed)["device_windows"]["state"] == "overlap-observed"


@pytest.mark.parametrize("inconsistent", ["running", "terminated"])
def test_both_sides_must_have_a_common_running_period(observed, inconsistent):
    active = observed[5]["items"][0]["status"]["containerStatuses"][0]["state"]["running"]
    active["startedAt"] = stamp(18)
    if inconsistent == "terminated":
        peer, worker = observed[7]["items"][0]["status"]["containerStatuses"]
        worker["state"]["terminated"]["startedAt"] = stamp(18)
        peer["state"]["terminated"]["finishedAt"] = stamp(17)
    result = audit.audit(*observed)
    assert result["device_windows"]["state"] == "insufficient-evidence"
    assert not result["device_windows"]["trial_window_complete"]


@pytest.mark.parametrize("which", [5, 7])
def test_both_initializer_snapshots_preserve_conflicts(observed, which):
    init = observed[which]["items"][0]["status"]["initContainerStatuses"][0]
    init["state"]["terminated"]["startedAt"] = "2026-01-01T00:00:08.500Z"
    observed[-1]["items"].append(competitor(6, 8))
    result = audit.audit(*observed)
    history = result["device_windows"]
    assert history["state"] == "overlap-observed" and history["overlap"] == 1
    assert not history["trial_window_complete"]
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert not result["admission"] and not result["reuse_authorized"]


@pytest.mark.parametrize("fault", ["missing", "restart", "late", "changed", "conflicting-id"])
def test_initializer_must_be_the_same_completed_stage_before_both_workers(observed, fault):
    init, final = (s["items"][0]["status"]["initContainerStatuses"][0] for s in (observed[5], observed[7]))
    if fault == "missing":
        init["state"]["terminated"].pop("finishedAt")
    elif fault == "restart":
        init["restartCount"] = 1
    elif fault == "late":
        for row in (init, final):
            row["state"]["terminated"]["finishedAt"] = stamp(11)
    elif fault == "conflicting-id":
        init["containerID"] = final["containerID"] = "containerd://first"
        init["state"]["terminated"]["containerID"] = "containerd://changed"
    else:
        init["containerID"], final["containerID"] = "containerd://first", "containerd://changed"
    result = audit.audit(*observed)
    assert result["device_windows"]["state"] == "insufficient-evidence"
    assert not result["device_windows"]["trial_window_complete"]


def test_other_pool_queue_can_run_elsewhere_without_hiding_a_binding_here(observed):
    pending = samples.exclusive_waiter()
    observed[5]["items"].append(pending)
    actual = deepcopy(pending)
    actual["spec"]["nodeName"] = "multi-card"
    actual["status"] = {"phase": "Running"}
    observed[-1]["items"].append(actual)
    result = audit.audit(*observed)
    assert result["device_windows"]["state"] == "no-overlap-in-snapshots"
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert not result["admission"] and not result["reuse_authorized"]
    actual["spec"]["nodeName"] = "workstation"
    with pytest.raises(ValueError, match="occupancy"):
        audit.audit(*observed)


@pytest.mark.parametrize("queued,completed", [(5, 7), (7, 5)])
def test_same_uid_cannot_be_a_different_pool_waiter_and_a_completed_local_task(observed, queued, completed):
    pending = samples.exclusive_waiter()
    ended = competitor(1, 5)
    ended["metadata"] = deepcopy(pending["metadata"])
    observed[queued]["items"].append(pending)
    observed[completed]["items"].append(ended)
    result = audit.audit(*observed)
    history = result["device_windows"]
    assert history["state"] == "insufficient-evidence" and history["unknown"] == 1
    assert history["completed_others"] == 1 and result["exit_codes"] == {"worker": 0, "simulator": 0}


@pytest.fixture
def qualified_records(observed, trial):
    _, values, priority, protected = trial
    values.update(workloadNamespace="validation")
    values["clusterConfiguration"].update(namespace="validation")
    for snapshot in (observed[5], observed[7]):
        spec = snapshot["items"][0]["spec"]
        spec.update(nodeSelector={"pool": "test", "nvidia.com/gpu.product": "fixture",
                                  preflight.MODE: "paired-time-slicing"},
                    priorityClassName="batch", preemptionPolicy="Never", priority=100)
        request = {"cpu": "6000m", "memory": "24Gi", "ephemeral-storage": "8192Mi"}
        spec["initContainers"][0].update(
            resources={"requests": request, "limits": dict(request)}, image=observed[2]["image"],
            env=[{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}, {"name": "CUDA_VISIBLE_DEVICES"}],
        )
    return observed, {"trial_values": values, "priority_class": priority, "protected_namespaces": protected}


def test_coherent_quota_and_actual_pod_are_evidence_only(qualified_records):
    observed, evidence = qualified_records
    before = deepcopy(qualified_records)
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"] == {"state": "matches-observations", "blocked_by": [], "missing": []}
    assert not result["admission"] and not result["reuse_authorized"] and before == qualified_records
    assert audit.audit(*observed)["trial_contract"]["state"] == "insufficient-evidence"


@pytest.mark.parametrize("which", [(5,), (7,), (5, 7)])
def test_object_count_includes_retained_pods_once_per_snapshot_even_on_other_nodes(qualified_records, which):
    observed, evidence = qualified_records
    for index in which:
        observed[index]["items"].append(competitor(1, 5, namespace="validation", host="other"))
    quota = evidence["trial_values"]["namespaceQuota"]
    assert audit.audit(*observed, **evidence)["trial_contract"]["state"] == "matches-observations"
    quota["count/pods"] = 2
    assert audit.audit(*observed, **evidence)["trial_contract"]["state"] == "matches-observations"
    quota["count/pods"] = 1
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"]["blocked_by"] == ["trial-namespace-pod-objects"]
    assert result["trial_contract"]["state"] == "blocked"
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert not result["admission"] and not result["reuse_authorized"]


@pytest.mark.parametrize("which", [5, 7])
@pytest.mark.parametrize("fault,expected", [
    ("priorityClassName", "placement"), ("priority", "priority-value"), ("preemptionPolicy", "placement"),
    ("mode", "placement"), ("selector", "placement"), ("init-cpu", "init-reservation"),
    ("mask", "init-device-visibility"), ("env-from", "init-device-visibility"),
    ("duplicate", "init-device-visibility"), ("unmasked", "init-device-visibility"),
    ("overhead", "pod-reservation"), ("image", "init-image"), ("runtime", "placement"),
    ("taint", "placement"), ("bound", "init-reservation"), ("actual", "init-reservation"),
])
def test_trial_pod_must_really_use_the_checked_quota_and_cpu_initializer(qualified_records, which, fault, expected):
    observed, evidence = qualified_records
    spec = observed[which]["items"][0]["spec"]
    init = spec["initContainers"][0]
    if fault in {"priorityClassName", "priority", "preemptionPolicy"}:
        spec[fault] = {"priorityClassName": "other", "priority": 101, "preemptionPolicy": "PreemptLowerPriority"}[fault]
    elif fault in {"mode", "selector"}:
        spec["nodeSelector"][preflight.MODE if fault == "mode" else "pool"] = "exclusive"
    elif fault == "taint":
        spec["tolerations"] = [{"operator": "Exists"}]
    elif fault == "runtime":
        spec["runtimeClassName"] = "other"
    elif fault == "init-cpu":
        init["resources"]["requests"]["cpu"] = "7"
    elif fault == "bound":
        init["resources"]["limits"]["memory"] = "25Gi"
    elif fault == "actual":
        row = observed[which]["items"][0]["status"]["initContainerStatuses"][0]
        row["resources"] = {"limits": {"memory": "25Gi"}}
    elif fault == "mask":
        init["env"][0]["value"] = "all"
    elif fault == "env-from":
        init["envFrom"] = [{"configMapRef": {"name": "injected"}}]
    elif fault == "duplicate":
        init["env"].append(dict(init["env"][0]))
    elif fault == "unmasked":
        init["env"][1]["valueFrom"] = {"fieldRef": {"fieldPath": "metadata.name"}}
    elif fault == "image":
        init["image"] = observed[2]["topology"]["simulator_image"]
    else:
        spec["overhead"] = {"cpu": "1m"}
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"]["state"] == "blocked"
    assert expected in result["trial_contract"]["blocked_by"]
    assert result["exit_codes"] == {"worker": 0, "simulator": 0} and not result["reuse_authorized"]


@pytest.mark.parametrize("fault", ["priority-class", "namespace", "protected", "quota", "partial", "missing"])
def test_projection_is_linked_to_the_trials_namespace_and_priority(qualified_records, fault):
    observed, evidence = qualified_records
    values = evidence["trial_values"]
    if fault == "priority-class":
        evidence["priority_class"]["preemptionPolicy"] = "PreemptLowerPriority"
    elif fault == "namespace":
        values["workloadNamespace"] = values["clusterConfiguration"]["namespace"] = "other"
    elif fault == "protected":
        evidence["protected_namespaces"].append("validation")
    elif fault == "quota":
        values["namespaceQuota"]["pods"] = 2
    elif fault == "partial":
        evidence.pop("priority_class")
        with pytest.raises(ValueError, match="together"):
            audit.audit(*observed, **evidence)
        return
    elif fault == "missing":
        observed[5]["items"][0]["spec"].pop("priorityClassName")
        observed[7]["items"][0]["spec"]["initContainers"][0].pop("env")
        assert audit.audit(*observed, **evidence)["trial_contract"]["state"] == "insufficient-evidence"
        return
    assert audit.audit(*observed, **evidence)["trial_contract"]["state"] == "blocked"


def test_cli_checks_trial_evidence_without_printing_ids(qualified_records, monkeypatch, tmp_path, capsys):
    observed, evidence = qualified_records
    args = ["audit", "--reserve-vram-mib", "4096"]
    keys = ["node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods",
            "trial-values", "priority-class"]
    for key, data in zip(keys, (*observed[:3], *observed[4:], evidence["trial_values"], evidence["priority_class"])):
        path = tmp_path / key
        path.write_text(json.dumps(data))
        args.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        audit.main()
    assert not capsys.readouterr().out
    args.extend(["--protect-namespace", "production"])
    audit.main()
    report = capsys.readouterr().out
    assert json.loads(report)["trial_contract"]["state"] == "matches-observations"
    assert observed[4]["gpu_uuid"] not in report and "containerd://" not in report
