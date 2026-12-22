"""Exercise probe evidence on simulated CUDA calls and saved scheduler observations."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import ctypes
import json
import time
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.models import AttemptFenced
from local_platform.native import allocated_resources
from scripts.dev import audit_gpu_probe as audit, plan_gpu_probe as probe
from tests.cluster_execution import test_gpu_pair_observations as history, test_plan_gpu_probe as samples

candidate = history.candidate
pair_run = history.pair_run
trial = history.trial
observed = history.observed
inputs = samples.inputs


@pytest.fixture
def evidence(inputs, observed, tmp_path, monkeypatch, request):
    if getattr(request, "param", None) == "runtime":
        samples.runtime_inputs(inputs)
    if getattr(request, "param", None) == "replica":
        inputs["profile"]["source_artifact"]["expanded_bytes"] = 10 * 1024**3
        history.samples.replica_site(inputs["trial_values"], inputs["profile"])
    inputs["trial_values"]["clusterConfiguration"]["profiles"] = [deepcopy(inputs["profile"])]
    args = samples.pinned(tmp_path, inputs)
    job = probe.draft(**args)["job"]
    witness = observed[4]
    data = {key: witness[key] for key in ("node_uid", "pod_uid", "job_uid", "gpu_uuid")}
    data.update(schema="sim-platform-gpu-probe-records.v1", cancelled=False)
    spec = job["spec"]["template"]["spec"]
    measurements = deepcopy(witness["evidence"])
    bootstrap = {"worker": measurements, "simulator": measurements.pop("simulator")}
    card = witness["gpu_uuid"]
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(ctypes, "CDLL", lambda name: samples.Driver(card))

    def run(container):
        role = container["name"]
        bootstrap[role].pop("image_digest")
        body, params = samples.loaded(container)
        body["time"] = SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: time.sleep(.001))
        return body["run"](*params, data["pod_uid"], tmp_path, samples.Driver(card),
                           lambda requirements, root: bootstrap[role], allocated_resources._verify_cuda)

    with ThreadPoolExecutor(max_workers=2) as pool:
        logs = {row["role"]: json.dumps(row) for row in pool.map(run, spec["containers"])}
    for name, index in (("active", 5), ("finished", 7)):
        snapshot = deepcopy(job)
        snapshot["metadata"].update(uid=data["job_uid"], resourceVersion="job-" + name)
        items = deepcopy(observed[index])
        items["metadata"]["resourceVersion"] = "list-" + name
        pod, = items["items"]
        pod["metadata"].update(namespace=job["metadata"]["namespace"], annotations=deepcopy(job["metadata"]["annotations"]))
        pod["metadata"]["ownerReferences"][0].update(apiVersion="batch/v1", name=job["metadata"]["name"])
        pod["spec"] = dict(deepcopy(spec), nodeName=inputs["node"]["metadata"]["name"])
        pod["status"].pop("initContainerStatuses")
        snapshot["status"] = dict(active=1)
        if name == "finished":
            snapshot["status"] = dict(succeeded=1, conditions=[dict(type="Complete", status="True")])
            for row in pod["status"]["containerStatuses"]:
                row["state"]["terminated"]["message"] = logs[row["name"]]
        data[name] = dict(node=deepcopy(inputs["node"]), pods=items, job=snapshot)
    drained = history.samples.inventory()
    drained["metadata"]["resourceVersion"] = "list-drained"
    data["drained"] = dict(node=deepcopy(inputs["node"]), pods=drained)
    return args, data


def options(root, evidence):
    args, data = evidence
    return dict(args, records=samples.pinned(root, {"records": data})["records"])


def command(opts):
    argv = []
    for key, value in opts.items():
        flag = "--" + key.replace("_", "-")
        if key == "protect_namespace":
            for ns in value:
                argv.extend([flag, ns])
        else:
            argv.extend([flag, *(value if isinstance(value, tuple) else [str(value)])])
    return argv


@pytest.mark.parametrize("evidence", ["default", "runtime", "replica"], indirect=True)
def test_saved_probe_round_trip_is_never_business_clearance(tmp_path, evidence, capsys):
    _, data = evidence
    spec = data["finished"]["pods"]["items"][0]["spec"]
    spec["containers"][0]["env"][-1]["valueFrom"]["fieldRef"]["apiVersion"] = "v1"
    spec["containers"][0]["resources"]["requests"]["memory"] = "16Gi"
    spec["volumes"][0]["emptyDir"]["sizeLimit"] = "6Gi"
    opts = options(tmp_path, evidence)
    assert audit.main(command(opts)) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result == audit.audit(**opts)
    assert result["state"] == "matches-observations"
    assert result["exit_codes"] == {"simulator": 0, "worker": 0}
    assert result["byte_roundtrip_reported"] and result["original_pod_absent"]
    assert result["observed_free_mib"] == {"worker": 22528, "simulator": 12288}
    assert result["business_projection"] == dict(
        production_exclusive_slots=2, physical_cards_per_trial=1, trial_shared_units={"worker": 1, "simulator": 1},
        init_gpu_units=0, required_free_mib=20480, minimum_observed_mib=12288,
        margin_after_reserve_mib=-8192, observed_state="insufficient", admission=False,
    )
    assert result["input_sha256"]["records"] == opts["records"][1]
    assert result["device_windows"]["state"] == "no-overlap-in-snapshots"
    assert not any(tag in raw for tag in (data["gpu_uuid"], data["job_uid"], data["pod_uid"], "containerd://"))
    assert not any(result[k] for k in ("admission", "approved", "qualified", "deployed", "submitted",
                                       "network_isolation_verified", "physical_release_verified", "reuse_authorized"))
    with (tmp_path / "records").open("a") as out:
        out.write(" ")
    with pytest.raises(SystemExit) as error:
        audit.main(command(opts))
    assert error.value.code == 2 and data["gpu_uuid"] not in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["empty", "not-list", "multiple", "drift"])
def test_draft_checks_registered_profile_when_supplied(tmp_path, inputs, failure):
    profile = deepcopy(inputs["profile"])
    config = inputs["trial_values"]["clusterConfiguration"]
    config["profiles"] = {"empty": [], "not-list": {}, "multiple": [profile, profile], "drift": [profile]}[failure]
    if failure == "drift":
        profile["budgets"]["wall_seconds"] += 1
    with pytest.raises(ValueError):
        probe.draft(**samples.pinned(tmp_path, inputs))


@pytest.mark.parametrize("free,margin,state", [
    (20479, -1, "insufficient"), (20480, 0, "fits-at-sampling"), (23000, 0, "fits-at-sampling"),
])
def test_combined_headroom_uses_one_card_and_keeps_the_class_cap(tmp_path, evidence, free, margin, state):
    _, data = evidence
    for row in data["finished"]["pods"]["items"][0]["status"]["containerStatuses"]:
        message = row["state"]["terminated"]
        doc = json.loads(message["message"])
        doc["bootstrap"]["gpu_devices"][0]["memory_free_mib"] = free
        message["message"] = json.dumps(doc)
    result = audit.audit(**options(tmp_path, evidence))
    measured = result["business_projection"]
    assert measured["observed_state"] == state
    assert measured["minimum_observed_mib"] == free
    assert measured["margin_after_reserve_mib"] == margin
    assert result["admission"] is measured["admission"] is False


@pytest.mark.parametrize("fault", ["init", "claim", "units", "selector", "image"])
def test_actual_renderer_must_match_the_original_exclusive_reservations(tmp_path, evidence, monkeypatch, fault):
    from scripts.dev import gpu_pair_records

    original = gpu_pair_records._pod_specification

    def changed(profile, **options):
        pod = original(profile, **options)
        if fault == "init":
            pod["initContainers"][0]["resources"]["requests"]["nvidia.com/gpu"] = "1"
        elif fault == "claim":
            pod["resourceClaims"] = [{"name": "another"}]
        elif fault == "units":
            pod["containers"][0]["resources"]["limits"]["nvidia.com/gpu"] = "2"
        elif fault == "selector":
            pod["nodeSelector"][audit.check.MODE] = "paired-time-slicing"
        else:
            pod["containers"][1]["image"] = pod["containers"][0]["image"]
        return pod

    monkeypatch.setattr(gpu_pair_records, "_pod_specification", changed)
    with pytest.raises(ValueError, match="reservation|budgeted|exclusive|images"):
        audit.audit(**options(tmp_path, evidence))


def ending(data):
    return data["finished"]["pods"]["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"]


@pytest.mark.parametrize("fault", ["missing", "truncated", "duplicates", "long", "role", "peer", "uid", "digest",
                                   "cpu", "free", "quota", "card", "admission", "bool", "multiple", "digest-field"])
def test_receipts_are_separate_from_exit_codes(tmp_path, evidence, fault):
    _, data = evidence
    message = ending(data)
    result = json.loads(message["message"])
    record = result["bootstrap"]
    if fault == "missing":
        message.pop("message")
    elif fault == "truncated":
        message["message"] = message["message"][:-1]
    elif fault == "duplicates":
        message["message"] = '{"admission":true,' + message["message"][1:]
    elif fault == "long":
        message["message"] += " " * 4096
    elif fault == "card":
        data["gpu_uuid"] = data["gpu_uuid"].replace("1", "2")
    else:
        if fault == "cpu":
            record["cpu_quota_slots"] = True
        elif fault == "free":
            record["gpu_devices"][0]["memory_free_mib"] = 99999
        elif fault == "quota":
            record["ephemeral_storage_free_mib"] = 1
        elif fault == "multiple":
            record["cuda_visible_uuids"] *= 2
        elif fault == "digest-field":
            record["image_digest"] = "untrusted"
        else:
            result.update({"role": dict(role="worker"), "peer": dict(peer="simulator"), "uid": dict(pod_uid="other"),
                           "digest": dict(exclusive_profile_sha256="0" * 64), "admission": dict(admission=True),
                           "bool": dict(byte_roundtrip=1)}[fault])
        message["message"] = json.dumps(result)
    report = audit.audit(**options(tmp_path, evidence))
    assert not report["byte_roundtrip_reported"] and report["original_pod_absent"]
    assert report["state"] == ("insufficient-evidence" if fault == "missing" else "blocked")
    assert not any(report["exit_codes"].values())
    assert report["business_projection"]["observed_state"] == "unknown"
    assert report["business_projection"]["margin_after_reserve_mib"] is None


@pytest.mark.parametrize("fault", ["unsafe", "incomplete", "cancelled", "not-deleting", "failed", "nonzero"])
def test_cancelled_and_failed_are_never_completed_reads(tmp_path, evidence, fault):
    _, data = evidence
    last = data["finished"]
    pod, = last["pods"]["items"]
    job = last["job"]
    ending(data)["exitCode"] = 137
    if fault != "nonzero":
        job["status"] = dict(failed=1, conditions=[dict(type="Failed", status="True")])
        pod["status"]["phase"] = "Failed"
    if fault not in ("failed", "nonzero"):
        data["cancelled"] = True
        pod["metadata"]["deletionTimestamp"] = history.stamp(25)
        job["metadata"].update(deletionTimestamp=history.stamp(25), finalizers=["foregroundDeletion"])
        job["status"] = dict(terminating=1)
        for row in pod["status"]["containerStatuses"]:
            row["state"]["terminated"].pop("message")
    if fault == "unsafe":
        job["metadata"]["finalizers"] = []
    if fault == "incomplete":
        pod["status"]["containerStatuses"].pop()
    if fault == "not-deleting":
        pod["metadata"].pop("deletionTimestamp")
    if fault in ("incomplete", "not-deleting"):
        with pytest.raises(ValueError):
            audit.audit(**options(tmp_path, evidence))
        return
    report = audit.audit(**options(tmp_path, evidence))
    assert report["cancelled"] is data["cancelled"]
    assert report["business_projection"]["observed_state"] == "unknown"
    assert not report["byte_roundtrip_reported"] and report["original_pod_absent"]
    assert report["exit_codes"]["simulator"] == 137
    assert (report["state"] == "matches-observations") is (fault == "cancelled")


@pytest.mark.parametrize("fault", ["pod", "name", "template", "binding", "owner", "job", "pending", "repeated",
                                   "retained", "restart", "overlap", "unknown", "node", "injected", "missing-image",
                                   "container", "image", "hung", "job-version", "job-count", "job-uid", "seen"])
def test_draft_binding_and_collection_cannot_be_inferred_from_good_logs(tmp_path, evidence, fault):
    _, data = evidence
    active, finished, drained = (data[key] for key in ("active", "finished", "drained"))
    pod, = active["pods"]["items"]
    job = finished["job"]
    if fault == "pod":
        pod["spec"]["containers"][1]["args"][-1] = "other"
    elif fault == "name":
        pod["metadata"]["name"] = "new-name"
    elif fault == "template":
        job["spec"]["template"]["spec"]["containers"][0]["lifecycle"] = {"postStart": {}}
    elif fault == "binding":
        pod["metadata"]["annotations"] = {}
    elif fault == "owner":
        pod["metadata"]["ownerReferences"][0]["name"] = "another-job"
    elif fault == "job":
        job["spec"]["backoffLimit"] = 1
    elif fault == "job-uid":
        data["job_uid"] = "wrong"
    elif fault == "job-count":
        job["status"]["succeeded"] = False
    elif fault == "job-version":
        job["metadata"]["resourceVersion"] = active["job"]["metadata"]["resourceVersion"]
    elif fault == "pending":
        drained["pods"]["items"].append(history.samples.pod("queued", host=""))
    elif fault == "repeated":
        drained["pods"]["metadata"]["resourceVersion"] = "v10"
    elif fault == "retained":
        drained["pods"]["items"] = finished["pods"]["items"]
    elif fault == "restart":
        pod["status"]["containerStatuses"][0]["restartCount"] = 1
    elif fault in ("overlap", "unknown"):
        drained["pods"]["items"].append(history.competitor(17, 22 if fault == "overlap" else 11))
    elif fault == "node":
        drained["node"]["metadata"]["uid"] = "replacement"
    elif fault == "injected":
        pod["spec"]["initContainers"] = [dict(name="extra")]
    elif fault == "missing-image":
        pod["status"]["containerStatuses"][0].pop("imageID")
    elif fault == "container":
        pod["status"]["containerStatuses"][0]["containerID"] = "changed"
    elif fault == "image":
        pod["status"]["containerStatuses"][0]["imageID"] = "changed"
    elif fault == "hung":
        ending(data).pop("finishedAt")
    elif fault == "seen":
        active["pods"]["metadata"]["resourceVersion"] = finished["pods"]["metadata"]["resourceVersion"]
    opts = options(tmp_path, evidence)
    if fault in ("pod", "template", "job-uid", "restart", "node", "injected"):
        with pytest.raises((ValueError, AttemptFenced)):
            audit.audit(**opts)
    else:
        assert audit.audit(**opts)["state"] != "matches-observations"


@pytest.mark.parametrize("field, value", [
    ("runtimeClassName", "other"), ("tolerations", [{"key": "gpu", "operator": "Exists", "effect": "NoSchedule"}]),
    ("nodeSelector", {"extra": "unexpected"}), ("affinity", {"podAffinity": {}}),
])
def test_reject_placement_injection_in_saved_probe(tmp_path, evidence, field, value):
    _, records = evidence
    for obj in (records["active"]["pods"]["items"][0], records["finished"]["job"]["spec"]["template"]):
        spec = obj["spec"]
        if field in {"nodeSelector", "affinity"}:
            spec[field].update(value)
        else:
            spec[field] = value
        with pytest.raises((ValueError, AttemptFenced)):
            audit.audit(**options(tmp_path, evidence))
        if field in {"nodeSelector", "affinity"}:
            spec[field].pop(next(iter(value)))
        else:
            spec.pop(field)


def test_probe_cannot_override_the_planned_process_identity(tmp_path, inputs):
    planned = probe.draft(**samples.pinned(tmp_path, inputs))["job"]["spec"]["template"]["spec"]
    actual = deepcopy(planned)
    side = actual["containers"][1]["securityContext"]
    side["runAsUser"] = planned["securityContext"]["runAsUser"]
    audit._spec(actual, planned, template=False)
    side["runAsUser"] += 1
    with pytest.raises(AttemptFenced):
        audit._spec(actual, planned, template=False)


def test_default_tolerations_are_compatible_with_the_frozen_runtime(tmp_path, inputs):
    samples.runtime_inputs(inputs)
    planned = probe.draft(**samples.pinned(tmp_path, inputs))["job"]["spec"]["template"]["spec"]
    pod = deepcopy(planned)
    pod["tolerations"].insert(0, {"key": "node.kubernetes.io/not-ready", "operator": "Exists",
                                  "effect": "NoExecute", "tolerationSeconds": 300})
    audit._spec(pod, planned, template=False)
    pod["tolerations"].pop()
    with pytest.raises(AttemptFenced):
        audit._spec(pod, planned, template=False)
