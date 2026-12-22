"""A frozen execution, a one-card projection, and independent observations. No cluster I/O."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from local_platform.cluster_execution.artifact_store.bundles import input_manifest
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE
from local_platform.cluster_execution.artifacts import MANIFEST_FILE, OBJECT_SCHEMA, digest
from local_platform.cluster_execution.configuration import ClusterConfiguration, ClusterProfile
from local_platform.cluster_execution.models import AttemptFenced, SCHEMA, document_digest
from local_platform.cluster_execution.protocol import AttemptProtocol
from scripts.dev import check_gpu_pair, plan_gpu_probe, project_gpu_pair as projection
from tests.cluster_execution import test_gpu_pair_observations as records, test_plan_gpu_probe as probe

candidate = records.candidate
pair_run = records.pair_run
trial = records.trial
observed = records.observed
inputs = probe.inputs


@pytest.fixture
def shared_inputs(observed, inputs):
    from tests.cluster_execution.test_paired_gpu_dispatch import shared

    profile = inputs["profile"]
    profile["gpu_class"] = shared(profile)["gpu_class"]
    observed[6]["apiVersion"] = "v1"
    observed[4]["evidence"]["simulator"]["gpu_devices"][0]["memory_free_mib"] = 20480
    return inputs


def pin(root, name, document):
    data = json.dumps(document).encode()
    path = root / name
    path.write_bytes(data)
    return str(path), sha256(data).hexdigest()


def revision(root, number, files):
    uid = f"00000000-0000-4000-8000-{number:012d}"
    items = [dict(path=k, size_bytes=len(data), sha256=sha256(data).hexdigest(),
                  version_id=f"v-{number}", object_key=f"private-prefix/{number}/{k}") for k, data in sorted(files.items())]
    doc = dict(schema_version=1, project_id="default", artifact_id=uid, revision=1, files=items,
               provenance_kind="IMPORT", provenance={"actor_id": "offline-test"})
    doc["sha256"] = digest(doc)
    return dict(ref=artifact_ref("default", uid, 1), sha256=doc["sha256"]), pin(root, f"revision-{number}", doc)


def prepare(tmp_path, observed, inputs, adapter="octo-simpler", warmup=0, *, replica=False):
    records.select_pair(observed, adapter)
    document = inputs["profile"]
    model, ref1 = revision(tmp_path, 1, {"model/checkpoint": b"model"})
    source, ref2 = revision(tmp_path, 2, {ARCHIVE: b"source"})
    document["model_artifact"] = model
    document["source_artifact"].update(source)
    inputs["pod_inventory"]["metadata"]["resourceVersion"] = "before"
    values = inputs["trial_values"]
    values["workloadNamespace"] = "validation"
    values["objectCAConfigMap"] = "test-object-ca"
    if replica:
        document["source_artifact"]["expanded_bytes"] = 24_662_037_938
        records.samples.replica_site(values, document)
    raw = values["clusterConfiguration"]
    raw.update(schema="sim-platform-cluster.v1", callback_url="https://controller.example/internal/v1",
               namespace="validation", profiles=[document], volumes=[], artifact_backend="s3",
               callback_ca_config_map="test-callbacks", labels={"app.kubernetes.io/instance": "trial"})
    invocation = {"frozen_operation": "private-operation"}
    if warmup:
        raw["evaluation_warmup_seconds"] = {document["id"]: warmup}
        invocation["warmup"] = {"idle_seconds": warmup}
    config = ClusterConfiguration.from_dict(raw)
    profile = config.profiles[document["id"]]
    if profile.gpu_class.paired_time_slicing:
        observed[4].pop("exclusive_profile_sha256")
        observed[4]["shared_profile_sha256"] = profile.sha256
    else:
        observed[4]["exclusive_profile_sha256"] = profile.sha256
    inventory, descriptor, _ = input_manifest({"trial.json": b"{}"})
    task, ref3 = revision(tmp_path, 3, {MANIFEST_FILE: descriptor, "files/trial.json": b"{}"})
    revisions = [ref1, ref2, ref3]
    payload = dict(schema=OBJECT_SCHEMA, artifact_ref=task["ref"], artifact_manifest_sha256=task["sha256"],
                   input_manifest_sha256=inventory, input_subdirectory="bundle", invocation=invocation,
                   inputs=dict(path=MANIFEST_FILE, size_bytes=len(descriptor), sha256=sha256(descriptor).hexdigest()))
    protocol = AttemptProtocol(None, config)
    protocol.artifacts = projection.SavedRevisions(revisions)
    request = protocol.frozen_request(handler="service.native", payload=payload, profile_id=profile.id)
    request.update(scope="evaluation", run_id="private-run-id")
    envelope = dict(request, schema=SCHEMA, attempt_id="attempt-" + "b" * 32,
                    fencing_token=1, request_sha256=document_digest(request))
    return probe.pinned(tmp_path, inputs), pin(tmp_path, "envelope", envelope), revisions


def calibration(inputs):
    from scripts.dev.configure_cluster_pools import capacity_plan
    profile = ClusterProfile.from_dict(inputs["profile"])
    return capacity_plan([inputs["node"]], [profile], 0, 0)


def capture(observed, job):
    template = job["spec"]["template"]
    active = deepcopy(job)
    active["metadata"].update(uid="trial-job", resourceVersion="r1")
    active["status"] = {"active": 1}
    finished = deepcopy(active)
    finished["metadata"].update(resourceVersion="r2")
    finished["status"] = {"succeeded": 1, "conditions": [{"type": "Complete", "status": "True"}]}
    for snapshot in (observed[5], observed[7]):
        pod = snapshot["items"][0]
        pod["metadata"].update(deepcopy(template["metadata"]))
        pod["metadata"]["ownerReferences"][0].update(name=active["metadata"]["name"], apiVersion="batch/v1")
        pod["spec"] = deepcopy(template["spec"])
        pod["spec"].update(nodeName="workstation", priority=100)
    drained = records.samples.inventory()
    drained["metadata"]["resourceVersion"] = "after"
    return dict(active=dict(node=observed[0], job=active, pods=observed[5]), witness=observed[4], cancelled=False,
                finished=dict(node=observed[6], job=finished, pods=observed[7]),
                drained=dict(node=observed[6], pods=drained))


@pytest.mark.parametrize("change", ["active", "finished", "drained"])
def test_shared_projection_rechecks_the_calibrated_identity_in_every_phase(tmp_path, observed, shared_inputs, change):
    opts, envelope, revisions = prepare(tmp_path, observed, shared_inputs)
    sizing = calibration(shared_inputs)
    opts["calibration"] = pin(tmp_path, "capacity", sizing)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    assert report["inputs"]["calibration"] == opts["calibration"][1]
    placement = job["spec"]["template"]["spec"]["affinity"]["nodeAffinity"]
    assert placement["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"] == [{
        "matchFields": [{"key": "metadata.name", "operator": "In", "values": ["workstation"]}],
    }]
    actual = capture(observed, job)
    args = arguments(opts, envelope, revisions)
    assert recheck(tmp_path, args, report, actual)["observations"] == "matches-frozen-request"
    actual[change]["node"] = deepcopy(actual[change]["node"])
    actual[change]["node"]["metadata"]["labels"]["nvidia.com/cuda.driver.rev"] = "changed"
    with pytest.raises(ValueError, match="calibration"):
        recheck(tmp_path, args, report, actual)


@pytest.mark.parametrize("change", ["blocked", "omitted", "wrong-name", "replaced", "unrelated"])
def test_sizing_must_select_this_profile_and_this_node_with_the_original_report(
        tmp_path, observed, shared_inputs, change):
    opts, envelope, revisions = prepare(tmp_path, observed, shared_inputs)
    sizing = calibration(shared_inputs)
    opts["calibration"] = pin(tmp_path, "capacity", sizing)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    status = sizing["gpu_profiles"][shared_inputs["profile"]["id"]]
    if change == "blocked":
        status["blocked_by"] = "shared-pool-limit"
    elif change == "omitted":
        sizing["gpu_node_bindings"].clear()
    elif change == "wrong-name":
        status["fitting_nodes"] = ["other"]
    elif change == "replaced":
        sizing["gpu_node_bindings"][status["profile_sha256"]]["workstation"] = "0" * 64
    else:
        sizing["inventory_source"] = "offline"
    opts["calibration"] = pin(tmp_path, "capacity-other", sizing)
    with pytest.raises(ValueError, match="calibration|projection pin"):
        recheck(tmp_path, arguments(opts, envelope, revisions), report, capture(observed, job))


def test_shared_projection_keeps_only_the_reserved_node(tmp_path, shared_inputs):
    sizing = calibration(shared_inputs)
    profile = ClusterProfile.from_dict(shared_inputs["profile"])
    current = sizing["gpu_node_bindings"][profile.sha256]
    current["other"] = "a" * 64
    sizing["gpu_profiles"][profile.id]["fitting_nodes"] = sorted(current)
    sizing["gpu_node_slots"]["other"] = 1
    args = profile, shared_inputs["node"]
    first = pin(tmp_path, "multi", sizing)
    assert projection._calibrated_nodes(first, *args) == {"workstation": current["workstation"]}
    sizing["gpu_node_slots"]["workstation"] = 2
    with pytest.raises(ValueError, match="calibration"):
        projection._calibrated_nodes(pin(tmp_path, "bad", sizing), *args)


def test_exclusive_projection_cannot_use_shared_calibration(tmp_path, observed, inputs):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs)
    opts["calibration"] = pin(tmp_path, "invalid", {})
    with pytest.raises(ValueError, match="shared request"):
        projection._project(envelope, revisions, opts)


def arguments(options, envelope, revisions):
    return {**options, "envelope": envelope, "revision": revisions}


def recheck(tmp_path, options, report, actual):
    return projection.check(**options, records=pin(tmp_path, "seen", actual),
                            projection_sha256=report["projection_sha256"])


@pytest.mark.parametrize("adapter,warmup", records.PAIRED_MODES)
def test_two_consumers_share_only_in_the_offline_projection(tmp_path, observed, inputs, adapter, warmup):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs, adapter, warmup)
    frozen = deepcopy(inputs)
    report, job, attempt, _ = projection._project(envelope, revisions, opts)
    args = arguments(opts, envelope, revisions)
    assert report == projection.check(**args)
    assert report["observations"] == "not-checked"
    assert report["schema"] == "sim-platform-paired-request.v1"
    assert set(report["inputs"]) == {"exclusive", "trial", "diagnostic", "envelope", "revisions"}
    template = job["spec"]["template"]["spec"]
    assert template["nodeSelector"][check_gpu_pair.MODE] == "paired-time-slicing"
    assert template["affinity"]["nodeAffinity"] and not template.get("nodeName")
    for item in template["containers"]:
        for r in item["resources"].values():
            assert r[check_gpu_pair.SHARED] == "1" and check_gpu_pair.GPU not in r
    init, = template["initContainers"]
    assert not any(k.startswith("nvidia.") for r in init["resources"].values() for k in r)
    result = recheck(tmp_path, args, report, capture(observed, job))
    assert result["observations"] == "matches-frozen-request"
    assert "startup" not in result and "shared_profile_sha256" not in result
    assert inputs == frozen and result["terminal_phase"] == "Succeeded"
    assert result["original_pod_absent"] and not result["physical_release_verified"]
    assert not any(result[k] for k in ("admission", "deployed", "submitted", "reuse_authorized", "qualified",
                                       "object_bytes_verified"))
    text = json.dumps(result)
    assert all(name not in text for name in ("private-", "trial-job", "spec", observed[4]["gpu_uuid"]))
    with pytest.raises(AttemptFenced, match="disjoint"):
        AttemptProtocol._validate_evidence(attempt, observed[4]["evidence"])


@pytest.mark.parametrize("adapter,warmup", records.PAIRED_MODES)
def test_original_shared_job_is_audited_without_a_probe_or_resource_rewrite(
        tmp_path, observed, shared_inputs, adapter, warmup):
    opts, envelope, revisions = prepare(tmp_path, observed, shared_inputs, adapter, warmup, replica=bool(warmup))
    args = arguments(opts, envelope, revisions)
    report, job, attempt, _ = projection._project(envelope, revisions, opts)
    assert report["schema"] == "sim-platform-shared-request.v1"
    assert report["shared_profile_sha256"] == attempt["envelope"]["profile_sha256"]
    assert report["inputs"]["shared"] == digest(job)
    assert "trial" not in report["inputs"] and "exclusive" not in report["inputs"]
    spec = job["spec"]["template"]["spec"]
    assert "affinity" not in spec and "nvidia.com/gpu.memory" not in spec["nodeSelector"]
    assert spec["nodeSelector"] == attempt["envelope"]["profile_snapshot"]["gpu_class"]["node_selector"]
    for item in spec["containers"]:
        for resources in item["resources"].values():
            assert resources[check_gpu_pair.SHARED] == "1" and check_gpu_pair.GPU not in resources
    AttemptProtocol._validate_evidence(attempt, observed[4]["evidence"])
    result = recheck(tmp_path, args, report, capture(observed, job))
    assert result["observations"] == "matches-frozen-request"
    assert result["startup"] == dict(state="matches-bootstrap", required_free_mib=20480,
                                     minimum_observed_mib=20480, margin_after_reserve_mib=0)
    assert not any(result[k] for k in ("admission", "qualified", "reuse_authorized", "submitted", "deployed",
                                       "object_bytes_verified", "physical_release_verified"))
    with pytest.raises(ValueError):
        plan_gpu_probe.draft(**opts)


@pytest.mark.parametrize("fault", ["witness", "old-key", "card", "selector", "placement", "whole", "init",
                                   "node", "memory"])
def test_shared_job_rejects_inconsistent_witness_or_placement_even_if_both_snapshots_agree(
        tmp_path, observed, shared_inputs, fault):
    opts, envelope, revisions = prepare(tmp_path, observed, shared_inputs)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    witness = observed[4]
    spec = job["spec"]["template"]["spec"]
    if fault == "witness":
        witness["shared_profile_sha256"] = "0" * 64
    elif fault == "old-key":
        witness["exclusive_profile_sha256"] = witness.pop("shared_profile_sha256")
    elif fault == "card":
        peer = witness["evidence"]["simulator"]
        peer["gpu_devices"][0]["uuid"] = peer["cuda_visible_uuids"][0] = "GPU-22222222-1111-2222-3333-111111111111"
    elif fault == "selector":
        spec["nodeSelector"]["nvidia.com/gpu.memory"] = "24576"
    elif fault == "placement":
        spec.update(plan_gpu_probe.trial_placement(observed[0], ClusterProfile.from_dict(shared_inputs["profile"])))
    elif fault == "whole":
        for resources in spec["containers"][1]["resources"].values():
            resources[check_gpu_pair.GPU] = resources.pop(check_gpu_pair.SHARED)
    elif fault == "init":
        for resources in spec["initContainers"][0]["resources"].values():
            resources[check_gpu_pair.SHARED] = "1"
    elif fault == "memory":
        for node in (observed[0], observed[6]):
            node["metadata"]["labels"]["nvidia.com/gpu.memory"] = "24564"
        for side in (witness["evidence"], witness["evidence"]["simulator"]):
            side["gpu_devices"][0]["memory_total_mib"] = 24564
    else:
        observed[6]["status"]["allocatable"][check_gpu_pair.SHARED] = "1"
    with pytest.raises((ValueError, AttemptFenced)):
        recheck(tmp_path, arguments(opts, envelope, revisions), report, capture(observed, job))


def test_shared_job_uses_only_the_frozen_reserve_and_reports_a_one_mib_deficit(
        tmp_path, observed, shared_inputs, capsys):
    opts, envelope, revisions = prepare(tmp_path, observed, shared_inputs)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    with pytest.raises(ValueError, match="reserve"):
        projection.check(**arguments(dict(opts, reserve_vram_mib=4095), envelope, revisions))
    cli = ["--protect-namespace", "production", "--protect-namespace", "controller",
           "--reserve-vram-mib", "4096", "--envelope", *envelope]
    for name in shared_inputs:
        cli.extend(["--" + name.replace("_", "-"), *opts[name]])
    for revision_pin in revisions:
        cli.extend(["--revision", *revision_pin])
    observed[4]["evidence"]["gpu_devices"][0]["memory_free_mib"] = 20479
    cli.extend(["--projection-sha256", report["projection_sha256"], "--records",
                *pin(tmp_path, "shared-records", capture(observed, job))])
    assert projection.main(cli) == 1
    text = capsys.readouterr().out
    result = json.loads(text)
    assert result["observations"] == "blocked"
    assert result["startup"]["state"] == "insufficient-vram"
    assert result["startup"]["margin_after_reserve_mib"] == -1
    assert all(value not in text for value in ("private-", "trial-job", "workstation", observed[4]["gpu_uuid"]))


@pytest.mark.parametrize("warmup", [0, 30])
def test_large_sources_require_the_pinned_read_only_replica_through_trial_readback(tmp_path, observed, inputs, warmup):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs, "pi05-robocasa", warmup, replica=True)
    args = arguments(opts, envelope, revisions)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    spec = job["spec"]["template"]["spec"]
    source, = [v for v in spec["volumes"] if v["name"] == "published-source"]
    assert source["persistentVolumeClaim"] == {"claimName": "scenes", "readOnly": True}
    result = recheck(tmp_path, args, report, capture(observed, job))
    assert result["observations"] == "matches-frozen-request" and not result["admission"]
    # Consistent Job and Pod snapshots cannot substitute a different enrolled seal.
    for container in (spec["initContainers"][0], spec["containers"][0]):
        seal = next(e for e in container["env"] if e["name"] == "SIM_PLATFORM_EVALUATION_INPUT_SEALS")
        seal["value"] = json.dumps({"model": "2" * 64, "source": "4" * 64}, sort_keys=True)
    with pytest.raises(ValueError, match="Incomplete or inconsistent trial evidence"):
        recheck(tmp_path, args, report, capture(observed, job))
    del inputs["trial_values"]["clusterConfiguration"]["evaluation_input_replicas"]
    with pytest.raises(ValueError, match="source.*storage"):
        projection.check(**arguments(probe.pinned(tmp_path, inputs), envelope, revisions))


@pytest.mark.parametrize("target,fault", [
    ("pod", "mount"), ("pod", "seal"), ("pod", "subpath"), ("pod", "shadow"), ("pod", "runtime"),
    ("job", "claim"), ("job", "writable"), ("job", "ephemeral"), ("job", "defaults"),
])
def test_standalone_trial_audit_checks_actual_replica_bindings(tmp_path, observed, inputs, target, fault):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs, "pi05-robotwin", replica=True)
    _, job, _, _ = projection._project(envelope, revisions, opts)
    captured = capture(observed, job)
    template = captured["finished"]["job"]["spec"]["template"]
    spec = observed[5]["items"][0]["spec"] if target == "pod" else template["spec"]
    volumes = {v["name"]: v for v in spec["volumes"]}
    init, = spec["initContainers"]
    peer = spec["containers"][1]
    mount, = [m for m in peer["volumeMounts"] if m["name"] == "published-model"]
    if fault == "mount":
        peer["volumeMounts"].remove(mount)
    elif fault == "seal":
        next(e for e in init["env"] if e["name"] == "SIM_PLATFORM_EVALUATION_INPUT_SEALS")["value"] = "{}"
    elif fault == "subpath":
        mount["subPath"] = "other"
    elif fault == "shadow":
        peer["volumeMounts"].append({"name": "policy-scratch", "mountPath": mount["mountPath"] + "/model"})
    elif fault == "runtime":
        next(e for e in init["env"] if e["name"] == "SIM_PLATFORM_RUNTIME_ROOT")["value"] = "/other"
    elif fault == "claim":
        volumes["published-source"]["persistentVolumeClaim"]["claimName"] = "other"
    elif fault == "writable":
        mount.pop("readOnly")
    elif fault == "ephemeral":
        del volumes["execution-inputs"]["emptyDir"]
        volumes["execution-inputs"]["ephemeral"] = {"volumeClaimTemplate": {}}
    else:
        mount.update(mountPropagation="None", subPathExpr="")
        next(m for m in init["volumeMounts"] if m["name"] == "execution-inputs").pop("readOnly")
        volumes["execution-inputs"]["emptyDir"]["sizeLimit"] = "8Gi"
    result = records.audit.audit(*observed, trial_values=inputs["trial_values"], priority_class=inputs["priority_class"],
                                 protected_namespaces=opts["protect_namespace"], expected_warmup_seconds=0,
                                 active_job=captured["active"]["job"], finished_job=captured["finished"]["job"],
                                 require_node_binding=True)
    contract = result["trial_contract" if target == "pod" else "job_contract"]
    if fault == "defaults":
        assert contract["state"] == "matches-observations"
    else:
        assert "evaluation-replica" in contract["blocked_by"]
    assert result["exit_codes"] == {"worker": 0, "policy": 0} and not result["admission"]


@pytest.mark.parametrize("fault", ["request", "attempt", "mount", "stage", "node", "uid", "placement", "incomplete"])
def test_records_that_agree_with_each_other_but_not_the_original_are_rejected(tmp_path, observed, inputs, fault):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    trial = job["spec"]["template"]
    spec = trial["spec"]
    if fault == "request":
        for doc in (job, trial):
            doc["metadata"]["annotations"]["execution.sim-platform.io/request-sha256"] = "1" * 64
    elif fault == "attempt":
        for doc in (job, trial):
            doc["metadata"]["labels"]["execution.sim-platform.io/attempt"] = "attempt-other"
    elif fault == "mount":
        next(m for m in spec["containers"][0]["volumeMounts"] if m["name"] == "execution-inputs")["mountPath"] = "/other"
    elif fault == "stage":
        spec["initContainers"][0]["image"] = "registry/another@sha256:" + "c" * 64
    elif fault == "placement":
        spec.pop("affinity")
    actual = capture(observed, job)
    if fault == "node":
        actual["active"]["node"] = deepcopy(actual["active"]["node"])
        actual["active"]["node"]["metadata"]["name"] = "another"
    if fault == "uid":
        actual["witness"]["node_uid"] = "reused"
    if fault == "incomplete":
        del actual["drained"]
    with pytest.raises((ValueError, AttemptFenced)):
        recheck(tmp_path, arguments(opts, envelope, revisions), report, actual)


@pytest.mark.parametrize("warmup", [None, {"idle_seconds": 30.0}, {"idle_seconds": True}])
def test_malformed_warmup_cannot_select_a_different_peer_command(tmp_path, observed, inputs, warmup):
    seconds = 1 if warmup and warmup["idle_seconds"] is True else 30
    _, envelope, revisions = prepare(tmp_path, observed, inputs, "pi05-robocasa", seconds)
    request = json.loads(Path(envelope[0]).read_bytes())
    request["payload"]["invocation"]["warmup"] = warmup
    cluster = ClusterConfiguration.from_dict(inputs["trial_values"]["clusterConfiguration"])
    protocol = AttemptProtocol(None, cluster)
    protocol.artifacts = projection.SavedRevisions(revisions)
    with pytest.raises(ValueError, match="warmup"):
        protocol.frozen_request(handler="service.native", payload=request["payload"], profile_id=request["profile_id"])


@pytest.mark.parametrize("scenario", ["cancel", "failed", "held", "reused-ordinal", "replaced"])
def test_only_a_consistent_exit_and_drain_match_a_recorded_request(tmp_path, observed, inputs, scenario):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs)
    report, job, _, _ = projection._project(envelope, revisions, opts)
    actual = capture(observed, job)
    args = arguments(opts, envelope, revisions)
    done = actual["finished"]
    pod, = done["pods"]["items"]
    status = pod["status"]
    status["phase"] = "Failed"
    status["containerStatuses"][0]["state"]["terminated"]["exitCode"] = 143
    done["job"]["status"] = {"failed": 1, "conditions": [{"type": "Failed", "status": "True"}]}
    if scenario == "cancel":
        actual["cancelled"] = True
        meta = done["job"]["metadata"]
        meta["deletionTimestamp"] = records.stamp(24)
        meta["finalizers"].append("foregroundDeletion")
        done["job"]["status"] = {"active": 1}
        pod["metadata"]["deletionTimestamp"] = records.stamp(30)
    if scenario in {"failed", "cancel"}:
        result = recheck(tmp_path, args, report, actual)
        assert result["terminal_phase"] == "Failed" and 143 in result["exit_codes"].values()
        assert result["cancelled"] == (scenario == "cancel")
        assert not result["qualified"] and not result["reuse_authorized"]
        return
    if scenario == "held":
        actual["drained"]["pods"]["items"].append(pod)
    elif scenario == "reused-ordinal":
        actual["drained"]["pods"]["metadata"]["resourceVersion"] = "before"
    else:
        actual["active"]["pods"]["items"][0]["status"]["containerStatuses"][0]["containerID"] += "-new"
    with pytest.raises(ValueError):
        recheck(tmp_path, args, report, actual)


def test_pretrial_pin_binds_runtime_placement_and_does_not_emit_private_content(tmp_path, observed, inputs, capsys):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs)
    cli = ["--protect-namespace", "production", "--protect-namespace", "controller",
           "--reserve-vram-mib", "4096", "--envelope", *envelope]
    for name in inputs:
        cli.extend(["--" + name.replace("_", "-"), *opts[name]])
    for revision_pin in revisions:
        cli.extend(["--revision", *revision_pin])
    projection.main(cli)
    report = json.loads(capsys.readouterr().out)
    _, job, _, _ = projection._project(envelope, revisions, opts)
    records_pin = pin(tmp_path, "observations", capture(observed, job))
    cli.extend(["--records", *records_pin, "--projection-sha256", report["projection_sha256"]])
    projection.main(cli)
    complete = capsys.readouterr().out
    assert json.loads(complete)["observations"] == "matches-frozen-request"
    assert "private-" not in complete and "workstation" not in complete and "trial-job" not in complete
    for index in (cli.index("--projection-sha256") + 1, cli.index("--envelope") + 2):
        other = cli.copy()
        other[index] = "0" * 64
        with pytest.raises(SystemExit) as exc:
            projection.main(other)
        assert exc.value.code == 2
        error = capsys.readouterr()
        assert not error.out and "private-" not in error.err and str(tmp_path) not in error.err


@pytest.mark.parametrize("fault", ["cold", "wrong-pin", "bytes", "extra", "callback", "budget", "pressure", "invocation"])
def test_input_pins_or_current_site_cannot_be_substituted(tmp_path, observed, inputs, fault):
    opts, envelope, revisions = prepare(tmp_path, observed, inputs)
    if fault == "cold":
        revisions.pop()
    elif fault == "wrong-pin":
        Path(envelope[0]).write_bytes(b"{}")
    elif fault == "bytes":
        doc = json.loads(Path(revisions[0][0]).read_bytes())
        doc["files"][0]["size_bytes"] += 1
        revisions[0] = pin(tmp_path, "altered", doc)
    elif fault == "extra":
        revisions.append(revision(tmp_path, 5, {"external": b"x"})[1])
    elif fault in {"callback", "invocation"}:
        doc = json.loads(Path(envelope[0]).read_bytes())
        if fault == "callback":
            doc["callback_url"] = "https://another.invalid/internal/v1"
        else:
            doc["payload"]["invocation"]["frozen_operation"] = "changed"
        envelope = pin(tmp_path, "other", doc)
    elif fault == "budget":
        opts["reserve_vram_mib"] += 1
    else:
        inputs["trial_values"]["namespaceQuota"]["requests.nvidia.com/gpu.shared"] = 0
        opts = probe.pinned(tmp_path, inputs)
    with pytest.raises((ValueError, KeyError)):
        projection.check(**arguments(opts, envelope, revisions))
