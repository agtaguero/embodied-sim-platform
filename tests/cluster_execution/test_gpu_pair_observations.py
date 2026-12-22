"""Recorded Pod histories and projected requests, without a device or cluster client."""

from copy import deepcopy
import json
import sys
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
from local_platform.cluster_execution.configuration import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.paired_peer_source import transport_sha256
from local_platform.cluster_execution.protocol import AttemptProtocol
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


def projected_job(observed, *, warmup=0):
    """Render the real exclusive template in memory. Only the trial projection changes the GPU pool."""
    profile = ClusterProfile.from_dict(observed[2])
    config = ClusterConfiguration("validation", "https://controller.example/internal/v1", {profile.id: profile}, (),
                                  artifact_backend="s3", token_path=None, ca_path=None,
                                  evaluation_warmup_seconds={profile.id: warmup} if warmup else {})

    class Renderer(ClusterExecutor):
        def __init__(self):
            self.configuration = config
            self.store = SimpleNamespace(manifest=lambda _: None, gpu_node_bindings=lambda _: None)
            self.object_ca_config_map = None

    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256,
                "requirements": profile.resources.to_dict(), "callback_url": config.callback_url,
                "image_digest": profile.image, "payload": {"schema": OBJECT_SCHEMA,
                "source_inputs": {"layout": profile.source_artifact["layout"]}}}
    if warmup:
        envelope["payload"]["invocation"] = {"warmup": {"idle_seconds": warmup}}
    attempt = {"attempt_id": "fixture-trial", "job_name": "sim-trial", "request_sha256": "a" * 64, "envelope": envelope}
    renderer = Renderer()
    job = renderer._manifest(attempt)
    template = job["spec"]["template"]
    renderer._validate_pod_spec(attempt, template)
    job["metadata"].update(uid="trial-job", resourceVersion="r1")
    job["status"] = {"active": 1}
    template["spec"]["nodeSelector"][preflight.MODE] = "paired-time-slicing"
    for container in template["spec"]["containers"]:
        for amounts in container["resources"].values():
            amounts[preflight.SHARED] = amounts.pop(preflight.GPU)
    for snapshot in (observed[5], observed[7]):
        pod = snapshot["items"][0]
        pod["metadata"].update(deepcopy(template["metadata"]))
        pod["metadata"]["ownerReferences"][0].update(name=job["metadata"]["name"], apiVersion="batch/v1")
        pod["spec"] = deepcopy(template["spec"])
        pod["spec"].update(nodeName="workstation", priority=100)
    return job


@pytest.fixture
def qualified_records(observed, trial):
    _, values, priority, protected = trial
    values.update(workloadNamespace="validation")
    values["clusterConfiguration"].update(namespace="validation")
    projected_job(observed)
    return observed, {"trial_values": values, "priority_class": priority, "protected_namespaces": protected}


def test_coherent_quota_and_actual_pod_are_evidence_only(qualified_records):
    observed, evidence = qualified_records
    before = deepcopy(qualified_records)
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"] == {"state": "matches-observations", "blocked_by": [], "missing": []}
    assert not result["admission"] and not result["reuse_authorized"] and before == qualified_records
    assert audit.audit(*observed)["trial_contract"]["state"] == "insufficient-evidence"


@pytest.mark.parametrize("which", [5, 7])
@pytest.mark.parametrize("fault,reason", [
    ("uid", "pod-uid"), ("duplicate", "pod-uid"), ("path", "request-envelope"),
    ("ipc-private", "pair-ipc"), ("ipc-source", "pair-ipc"), ("ipc-shadow", "pair-ipc"),
    ("envelope-write", "request-envelope"), ("envelope-source", "request-envelope"),
    ("worker", "entrypoint"), ("device", "device-environment"), ("injected", "environment-source"),
    ("token", "peer-credentials"), ("user", "process-identity"), ("override", "process-identity"),
    ("privilege", "container-isolation"), ("host", "pod-isolation"), ("account", "pod-isolation"),
    ("request", "request-binding"), ("owner", "job-owner"),
])
def test_trial_must_preserve_the_two_containers_shared_request_and_channel(qualified_records, which, fault, reason):
    observed, evidence = qualified_records
    pod = observed[which]["items"][0]
    spec = pod["spec"]
    worker, peer = spec["containers"]
    init = spec["initContainers"][0]
    env = {v["name"]: v for v in peer["env"]}
    mounts = {m["name"]: m for m in peer["volumeMounts"]}
    volumes = {v["name"]: v for v in spec["volumes"]}
    if fault == "uid":
        env["SIM_PLATFORM_POD_UID"]["valueFrom"]["fieldRef"]["fieldPath"] = "metadata.name"
    elif fault == "duplicate":
        peer["env"].append(deepcopy(env["SIM_PLATFORM_POD_UID"]))
    elif fault == "path":
        env["SIM_PLATFORM_JOB_ENVELOPE_PATH"]["value"] = "/tmp/different.json"
    elif fault == "ipc-private":
        mounts["execution-ipc"]["subPath"] = "peer-only"
    elif fault == "ipc-source":
        volumes["execution-ipc"].update(persistentVolumeClaim={"claimName": "other"})
    elif fault == "ipc-shadow":
        peer["volumeMounts"].append({"name": "simulator-scratch", "mountPath": "/run/sim-pair/control"})
    elif fault == "envelope-write":
        mounts["execution-request"]["readOnly"] = False
    elif fault == "envelope-source":
        volumes["execution-request"]["configMap"]["name"] = "unrelated"
    elif fault == "worker":
        worker["command"] = ["true"]
    elif fault == "device":
        worker["env"].append({"name": "NVIDIA_VISIBLE_DEVICES", "value": "all"})
    elif fault == "injected":
        peer["envFrom"] = [{"configMapRef": {"name": "unknown"}}]
    elif fault == "token":
        peer["env"].append({"name": "SIM_PLATFORM_WORKER_TOKEN", "value": "synthetic-redacted"})
    elif fault == "user":
        spec["securityContext"]["runAsUser"] = 0
    elif fault == "override":
        peer["securityContext"]["runAsGroup"] = 0
    elif fault == "privilege":
        init["securityContext"]["privileged"] = True
    elif fault == "host":
        spec["hostIPC"] = True
    elif fault == "account":
        spec["automountServiceAccountToken"] = True
    elif fault == "request":
        pod["metadata"]["annotations"]["execution.sim-platform.io/request-sha256"] = "f" * 64
    else:
        pod["metadata"]["ownerReferences"][0]["name"] = "other"
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"]["state"] == "blocked"
    assert reason in result["trial_contract"]["blocked_by"]
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert not result["admission"] and not result["reuse_authorized"]
    assert "synthetic-redacted" not in json.dumps(result)


def test_missing_lifecycle_fields_do_not_imply_a_match_or_discard_exit_codes(qualified_records):
    observed, evidence = qualified_records
    peer = observed[5]["items"][0]["spec"]["containers"][1]
    peer["volumeMounts"] = [m for m in peer["volumeMounts"] if m["name"] != "execution-ipc"]
    peer["env"] = [v for v in peer["env"] if v["name"] != "SIM_PLATFORM_POD_UID"]
    observed[7]["items"][0]["spec"].pop("securityContext")
    result = audit.audit(*observed, **evidence)
    assert result["trial_contract"]["state"] == "insufficient-evidence"
    assert {"pair-ipc", "pod-uid", "process-identity"} <= set(result["trial_contract"]["missing"])
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}


def job_observations(observed, *, warmup=0):
    active = projected_job(observed, warmup=warmup)
    done = deepcopy(active)
    done["metadata"]["resourceVersion"] = "r2"
    done["status"] = {"succeeded": 1, "conditions": [{"type": "Complete", "status": "True"}]}
    return {"active_job": active, "finished_job": done}


def select_pair(observed, adapter):
    if adapter == "octo-simpler":
        return
    doc, witness = observed[2], observed[4]
    original = doc["topology"]
    topology = doc["topology"] = {
        "kind": "simulator-policy", "adapter": adapter,
        "policy_image": original["simulator_image"], "policy_resources": original["simulator_resources"],
    }
    if adapter == "pi05-robodojo":
        doc["id"] = "robodojo-pi05-seed0"
        topology["checkpoint_id"] = doc["id"]
        doc["source_artifact"].update(layout="robodojo-native/assets-stack-bowls-seed0",
                                      file_count=274, expanded_bytes=464945233)
    else:
        family = adapter.removeprefix("pi05-")
        doc["id"] = adapter
        doc["qualification"] = {family: {"binding_path": "$model/binding.json", "native_source": "source",
                                        "native_python": "bench/bin/python", "model_python": "openpi/bin/python"}}
        if family == "robotwin":
            topology["transport_sha256"] = transport_sha256()
            doc["source_artifact"]["layout"] = "robotwin-native/serial-easy-v4"
        else:
            doc["source_artifact"]["layout"] = "robocasa-native/pretrain-v4"
    witness["exclusive_profile_sha256"] = ClusterProfile.from_dict(doc).sha256
    witness["evidence"]["policy"] = witness["evidence"].pop("simulator")
    for index in (5, 7):
        for row in observed[index]["items"][0]["status"]["containerStatuses"]:
            if row["name"] == "simulator":
                row["name"] = "policy"


PAIRED_MODES = [
    ("octo-simpler", 0), ("pi05-robodojo", 0), ("pi05-robotwin", 0), ("pi05-robotwin", 30),
    ("pi05-robocasa", 0), ("pi05-robocasa", 30),
]


@pytest.mark.parametrize("adapter,warmup", PAIRED_MODES)
def test_both_directions_bind_the_job_without_authorizing_the_device(qualified_records, adapter, warmup):
    observed, evidence = qualified_records
    select_pair(observed, adapter)
    if warmup:
        evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = {observed[2]["id"]: warmup}
        evidence["expected_warmup_seconds"] = warmup
    jobs = job_observations(observed, warmup=warmup)
    for index in (5, 7):
        spec = observed[index]["items"][0]["spec"]
        for container in (*spec["containers"], *spec["initContainers"]):
            for entry in container["env"]:
                if entry["name"] == "SIM_PLATFORM_POD_UID":
                    entry["valueFrom"]["fieldRef"]["apiVersion"] = "v1"
                if entry["name"] == "CUDA_VISIBLE_DEVICES":
                    entry.pop("value", None)
        spec["containers"][0]["resources"]["requests"]["cpu"] = "4000m"
        spec["containers"].reverse()
    before = deepcopy((observed, jobs))
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["trial_contract"]["state"] == result["job_contract"]["state"] == "matches-observations"
    assert not result["reuse_authorized"] and not result["admission"] and before == (observed, jobs)
    profile = ClusterProfile.from_dict(observed[2])
    envelope = {"profile_snapshot": profile.snapshot(), "requirements": profile.resources.to_dict(),
                "image_digest": profile.image}
    with pytest.raises(AttemptFenced, match="disjoint"):
        AttemptProtocol._validate_evidence({"envelope": envelope}, observed[4]["evidence"])
    assert audit.audit(*observed, **evidence)["job_contract"]["state"] == "insufficient-evidence"
    del jobs["finished_job"]
    assert audit.audit(*observed, **evidence, **jobs)["job_contract"]["missing"] == ["finished-job"]


def four_specs(observed, jobs):
    return [observed[index]["items"][0]["spec"] for index in (5, 7)] + [
        job["spec"]["template"]["spec"] for job in jobs.values()]


@pytest.mark.parametrize("adapter,warmup", PAIRED_MODES)
@pytest.mark.parametrize("fault", ["command", "args"])
def test_consistent_wrong_peer_in_both_jobs_and_pods_is_not_a_reference(qualified_records, adapter, warmup, fault):
    observed, evidence = qualified_records
    select_pair(observed, adapter)
    jobs = job_observations(observed, warmup=warmup)
    if warmup:
        evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = {observed[2]["id"]: warmup}
        evidence["expected_warmup_seconds"] = warmup
    for spec in four_specs(observed, jobs):
        peer = spec["containers"][1]
        if fault == "command":
            peer["command"] = ["python", "-m", "local_platform.libero_execution.paired"]
        else:
            peer["args"] = ["extra"]
    result = audit.audit(*observed, **evidence, **jobs)
    for key in ("trial_contract", "job_contract"):
        assert "entrypoint" in result[key]["blocked_by"]
    assert not result["admission"] and not result["reuse_authorized"] and not any(result["exit_codes"].values())


@pytest.mark.parametrize("fault", ["unsupported", "unregistered", "changed", "one-side", "duplicate", "indirect", "init"])
def test_warmup_cannot_be_derived_from_observed_peer_commands(qualified_records, fault):
    observed, evidence = qualified_records
    if fault != "unsupported":
        select_pair(observed, "pi05-robotwin")
    jobs = job_observations(observed)
    if fault not in {"unsupported", "unregistered"}:
        evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = {observed[2]["id"]: 30}
    for index, spec in enumerate(four_specs(observed, jobs)):
        mark = {"name": "SIM_PLATFORM_EVALUATION_WARMUP", "value": "1"}
        if fault == "changed" and index in (0, 2):
            continue
        if fault == "indirect":
            mark = {"name": mark["name"], "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}
        if fault == "init":
            spec["initContainers"][0]["env"].append(mark)
            continue
        for row in spec["containers"]:
            if fault == "one-side" and row["name"] == "worker":
                continue
            row["env"].append(mark)
            if fault == "duplicate":
                row["env"].append(dict(mark))
    result = audit.audit(*observed, **evidence, **jobs)
    for key in ("trial_contract", "job_contract"):
        assert "warmup" in result[key]["blocked_by"]


@pytest.mark.parametrize("adapter", ["pi05-robotwin", "pi05-robocasa"])
@pytest.mark.parametrize("warmup", [0, 30])
def test_optional_warmup_needs_the_original_intent(qualified_records, adapter, warmup):
    observed, evidence = qualified_records
    select_pair(observed, adapter)
    jobs = job_observations(observed, warmup=warmup)
    evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = {observed[2]["id"]: 30}
    for expected, state in ((None, "insufficient-evidence"), (warmup, "matches-observations"),
                            (30 - warmup, "blocked"), (31, "blocked")):
        result = audit.audit(*observed, **evidence, **jobs, expected_warmup_seconds=expected)
        assert result["trial_contract"]["state"] == result["job_contract"]["state"] == state
        assert result["admission"] is result["reuse_authorized"] is False


@pytest.mark.parametrize("settings", [[], {"pi05-robotwin": 0}, {"pi05-robotwin": True}, {"pi05-robotwin": 3601}])
def test_invalid_site_warmup_is_not_an_ordinary_profile(qualified_records, settings):
    observed, evidence = qualified_records
    select_pair(observed, "pi05-robotwin")
    jobs = job_observations(observed)
    evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = settings
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["job_contract"]["state"] == result["trial_contract"]["state"] == "blocked"
    assert not any(result["exit_codes"].values())


def test_warmup_snapshot_alone_cannot_authorize_a_site(qualified_records):
    observed, _ = qualified_records
    select_pair(observed, "pi05-robocasa")
    jobs = job_observations(observed, warmup=30)
    for expected in (None, 30):
        result = audit.audit(*observed, **jobs, expected_warmup_seconds=expected)
        for key in ("trial_contract", "job_contract"):
            assert "warmup-configuration" in result[key]["missing"]
            assert result[key]["state"] == "insufficient-evidence"
    for invalid in (True, -1, 3601):
        with pytest.raises(ValueError, match="warmup idle"):
            audit.audit(*observed, **jobs, expected_warmup_seconds=invalid)


def test_missing_environment_does_not_hide_unrelated_commands(qualified_records):
    observed, evidence = qualified_records
    jobs = job_observations(observed)
    for spec in four_specs(observed, jobs):
        for row in spec["containers"]:
            del row["env"]
        spec["containers"][1]["command"] = ["python", "-m", "local_platform.robocasa_execution.paired"]
    result = audit.audit(*observed, **evidence, **jobs)
    assert "entrypoint" in result["trial_contract"]["blocked_by"]
    assert "entrypoint" in result["job_contract"]["blocked_by"]


@pytest.mark.parametrize("fault", ["no-command", "non-python", "arguments", "wrong-mode", "wrong-peer"])
def test_missing_site_does_not_hide_peer_contradictions(qualified_records, fault):
    observed, _ = qualified_records
    select_pair(observed, "pi05-robocasa")
    jobs = job_observations(observed, warmup=30)
    for spec in four_specs(observed, jobs):
        peer = spec["containers"][1]
        if fault == "wrong-mode":
            for row in spec["containers"]:
                del row["env"]
            peer["command"] = ["python", "-m", "local_platform.robocasa_execution.paired"]
        elif fault == "wrong-peer":
            peer["command"] = ["python", "-m", "local_platform.libero_execution.paired"]
        elif fault == "non-python":
            peer["command"][0] = "other"
        else:
            peer["args"] = ["extra"]
            if fault == "no-command":
                del peer["command"]
    result = audit.audit(*observed, **jobs, expected_warmup_seconds=30 if fault == "wrong-mode" else None)
    for key in ("trial_contract", "job_contract"):
        assert "entrypoint" in result[key]["blocked_by"]
        assert "warmup-configuration" in result[key]["missing"]


@pytest.mark.parametrize("when", ["active_job", "finished_job"])
@pytest.mark.parametrize("fault", [
    "parallelism", "completions", "backoffLimit", "suspend", "activeDeadlineSeconds", "uid", "namespace",
    "request", "podFailurePolicy", "completionMode", "count", "condition", "template", "command", "resources",
    "name", "deleted", "uncounted", "ready", "init-env", "version", "runtime",
])
def test_job_or_template_contradictions_do_not_erase_observed_exits(qualified_records, when, fault):
    observed, evidence = qualified_records
    jobs = job_observations(observed)
    job = jobs[when]
    spec = job["spec"]
    peer = spec["template"]["spec"]["containers"][1]
    if fault in {"uid", "namespace", "name"}:
        job["metadata"][fault] = "other"
    elif fault == "deleted":
        job["metadata"]["deletionTimestamp"] = stamp(31)
    elif fault == "version":
        job["metadata"]["resourceVersion"] = "r2" if when == "active_job" else "r1"
    elif fault == "request":
        job["metadata"]["annotations"]["execution.sim-platform.io/request-sha256"] = "c" * 64
    elif fault == "template":
        spec["template"]["spec"]["nodeSelector"][preflight.MODE] = "exclusive"
    elif fault == "runtime":
        spec["template"]["spec"]["runtimeClassName"] = "unexpected"
    elif fault == "init-env":
        entries = spec["template"]["spec"]["initContainers"][0]["env"]
        next(e for e in entries if e["name"] == "NVIDIA_VISIBLE_DEVICES")["value"] = "all"
    elif fault == "command":
        peer["command"] = ["python", "-m", "unknown"]
    elif fault == "resources":
        peer["resources"]["limits"][preflight.SHARED] = "2"
    elif fault == "count":
        job["status"]["active"] = 2
    elif fault == "uncounted":
        job["status"]["uncountedTerminatedPods"] = {"failed": ["unexpected-sibling"]}
    elif fault == "ready":
        job["status"]["ready"] = 2
    elif fault == "condition":
        job["status"]["conditions"] = [{"type": "Failed", "status": "True"}]
    else:
        spec[fault] = {"suspend": True, "podFailurePolicy": {}, "completionMode": "Indexed"}.get(fault, 2)
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["job_contract"]["state"] == "blocked"
    assert result["exit_codes"] == {"worker": 0, "simulator": 0}
    assert not result["admission"] and not result["reuse_authorized"]


def test_failed_job_is_a_valid_observation_and_gaps_are_reported(qualified_records):
    observed, evidence = qualified_records
    jobs = job_observations(observed)
    status = observed[7]["items"][0]["status"]
    status["phase"] = "Failed"
    status["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 143
    end = jobs["finished_job"]
    end["status"] = {"failed": 1, "conditions": [{"type": "Failed", "status": "True"}]}
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["job_contract"]["state"] == "matches-observations" and result["exit_codes"]["simulator"] == 143
    end["status"] = {"uncountedTerminatedPods": {"failed": [observed[4]["pod_uid"]]}}
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["job_contract"]["state"] == "insufficient-evidence" and result["exit_codes"]["simulator"] == 143
    end.pop("status")
    result = audit.audit(*observed, **evidence, **jobs)
    assert result["job_contract"]["state"] == "insufficient-evidence" and result["exit_codes"]["simulator"] == 143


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
    masks = {entry["name"]: entry for entry in init["env"]}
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
        masks["NVIDIA_VISIBLE_DEVICES"]["value"] = "all"
    elif fault == "env-from":
        init["envFrom"] = [{"configMapRef": {"name": "injected"}}]
    elif fault == "duplicate":
        init["env"].append(dict(masks["NVIDIA_VISIBLE_DEVICES"]))
    elif fault == "unmasked":
        masks["CUDA_VISIBLE_DEVICES"]["valueFrom"] = {"fieldRef": {"fieldPath": "metadata.name"}}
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


@pytest.mark.parametrize("warmup", [0, 30])
def test_cli_checks_trial_evidence_without_printing_ids(qualified_records, monkeypatch, tmp_path, capsys, warmup):
    observed, evidence = qualified_records
    if warmup:
        select_pair(observed, "pi05-robocasa")
        evidence["trial_values"]["clusterConfiguration"]["evaluation_warmup_seconds"] = {observed[2]["id"]: warmup}
    jobs = job_observations(observed, warmup=warmup)
    args = ["audit", "--reserve-vram-mib", "4096"]
    keys = ["node", "plugin", "profile", "witness", "active-pods", "final-node", "finished-pods",
            "trial-values", "priority-class", "active-job", "finished-job"]
    for key, data in zip(keys, (*observed[:3], *observed[4:], evidence["trial_values"], evidence["priority_class"],
                                jobs["active_job"], jobs["finished_job"]), strict=True):
        path = tmp_path / key
        path.write_text(json.dumps(data))
        args.extend(["--" + key, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        audit.main()
    assert not capsys.readouterr().out
    args.extend(["--protect-namespace", "production"])
    if warmup:
        audit.main()
        assert json.loads(capsys.readouterr().out)["trial_contract"]["state"] == "insufficient-evidence"
        args.extend(["--expected-warmup-seconds", str(warmup)])
    audit.main()
    report = capsys.readouterr().out
    assert json.loads(report)["trial_contract"]["state"] == "matches-observations"
    assert json.loads(report)["job_contract"]["state"] == "matches-observations"
    assert "sim-trial" not in report and observed[4]["job_uid"] not in report
    assert observed[4]["gpu_uuid"] not in report and "containerd://" not in report
