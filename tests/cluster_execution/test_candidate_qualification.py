"""Verify qualification against returned Job and Pod identities without accessing a cluster."""

from copy import deepcopy
import json

import pytest

from scripts.dev import image_promotion as promotion


DIGEST = "sha256:" + "a" * 64
CONFIG = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64
ROLE = "postgres"
NAMESPACE = "acceptance"
JOB = "check-postgres"
CANDIDATE = "local.invalid:5001/sim-platform-build/postgres@" + DIGEST
REF = "docker.io/library/postgres"
CATALOG = {ROLE: {"upstream": REF, "digest": DIGEST}}
RECEIPT = {"role": ROLE, "manifest_digest": DIGEST, "upstream": REF + "@" + DIGEST}
SITE = {"candidate": {"pull": "local.invalid:5001"}, "qualificationNamespace": NAMESPACE, "kubectl": ["kubectl"]}


@pytest.fixture
def resources(monkeypatch):
    container = {"name": "test", "image": CANDIDATE, "args": ["check"]}
    helper = {"name": "helper", "image": "other@" + OTHER}
    meta = {"name": JOB, "uid": "job-a", "namespace": NAMESPACE, "labels": {"sim-platform.io/qualification-role": ROLE}}
    job = {"kind": "Job", "metadata": meta,
           "spec": {"template": {"spec": {"containers": [container, helper]}}},
           "status": {"conditions": [{"type": "Complete", "status": "True"}], "succeeded": 1}}
    pod = {
        "metadata": {"uid": "pod-a", "namespace": NAMESPACE,
                     "ownerReferences": [{"uid": "job-a", "kind": "Job", "controller": True, "name": JOB}]},
        "spec": deepcopy(job["spec"]["template"]["spec"]),
        "status": {"phase": "Succeeded", "containerStatuses": [
            {"name": "test", "imageID": "containerd://" + CONFIG, "state": {"terminated": {"exitCode": 0}}},
            {"name": "helper", "imageID": "helper@" + OTHER, "state": {"terminated": {"exitCode": 0}}},
        ]},
    }
    pods = [pod]

    class Local:
        def closure(self, repo, digest):
            assert (repo, digest) == ("sim-platform-build/postgres", DIGEST)
            return {DIGEST}

        def manifest(self, repo, digest):
            return digest, None, json.dumps({"config": {"digest": CONFIG}})

    def command(argv):
        assert argv[:4] == ["kubectl", "-n", NAMESPACE, "get"] and argv[-2:] == ["-o", "json"]
        if argv[4] == "job":
            assert argv[5] == JOB
            return job
        assert argv[4:-2] == ["pods", "-l", "batch.kubernetes.io/controller-uid=job-a"]
        return {"items": pods}

    monkeypatch.setattr(promotion, "client", lambda _: Local())
    monkeypatch.setattr(promotion, "command_json", command)
    return job, pods


def qualify():
    return promotion.qualify(SITE, RECEIPT, CATALOG, JOB)


def test_bind_pending_job_to_every_completed_pod_and_preserve_runtime_ids(resources):
    job, pods = resources
    second = deepcopy(pods[0])
    second["metadata"]["uid"] = "pod-b"
    second["status"]["containerStatuses"][0]["imageID"] = CANDIDATE
    pods.insert(0, second)
    pods.append({"metadata": {"uid": "old-attempt"}, "status": {"phase": "Failed"}})
    job["status"]["succeeded"] = 2
    result = qualify()
    assert result["podUID"] == "pod-a" and result["jobUID"] == "job-a" and result["container"] == "test"
    assert result["podImages"] == {"pod-a": "containerd://" + CONFIG, "pod-b": CANDIDATE}
    assert result["imageID"] == result["podImages"][result["podUID"]]
    pods[1]["status"]["containerStatuses"][0]["imageID"] = OTHER
    with pytest.raises(ValueError, match="successful exit"):
        qualify()


@pytest.mark.parametrize("field", ["plan", "stage"])
@pytest.mark.parametrize("fault", [None, "job-only", "template", "first", "second", "missing", "invalid-token"])
def test_site_binding_comes_from_the_template_and_every_successful_pod(resources, field, fault):
    job, pods = resources
    key = f"sim-platform.io/qualification-{field}-sha256"
    pins = {"plan_sha256": "d" * 64, "stage_sha256": "f" * 64}
    annotations = {promotion.QUALIFICATION_PLAN: pins["plan_sha256"], promotion.QUALIFICATION_STAGE: pins["stage_sha256"]}
    job["metadata"]["annotations"] = annotations
    job["spec"]["template"]["metadata"] = {"annotations": annotations.copy()}
    pods[0]["metadata"]["annotations"] = annotations.copy()
    pods.append(deepcopy(pods[0]))
    pods[1]["metadata"]["uid"] = "pod-b"
    job["status"]["succeeded"] = 2
    prior = "e" * 64
    if fault == "job-only":
        del job["spec"]["template"]["metadata"]["annotations"][key]
    elif fault == "template":
        job["spec"]["template"]["metadata"]["annotations"][key] = prior
    elif fault in {"first", "second"}:
        pods[int(fault == "second")]["metadata"]["annotations"][key] = prior
    elif fault == "missing":
        del pods[1]["metadata"]["annotations"][key]
    elif fault == "invalid-token":
        pins[field + "_sha256"] = annotations[key][:12]
        for item in (job["spec"]["template"], *pods):
            item["metadata"]["annotations"][key] = pins[field + "_sha256"]
    if fault:
        with pytest.raises(ValueError, match="qualification plan|qualification staging"):
            promotion.qualify(SITE, RECEIPT, CATALOG, JOB, **pins)
    else:
        report = promotion.qualify(SITE, RECEIPT, CATALOG, JOB, **pins)
        assert report["qualificationPlanSha256"] == pins["plan_sha256"] and len(report["podImages"]) == 2
        assert report["qualificationStageSha256"] == pins["stage_sha256"]


def test_only_the_selected_container_can_qualify_the_digest(resources):
    job, pods = resources
    template = job["spec"]["template"]["spec"]["containers"]
    template[1]["image"] = pods[0]["spec"]["containers"][1]["image"] = CANDIDATE
    pods[0]["status"]["containerStatuses"][1]["imageID"] = CANDIDATE
    with pytest.raises(ValueError, match="unique candidate"):
        qualify()
    job["metadata"]["annotations"] = {"sim-platform.io/qualification-container": "test"}
    assert qualify()["container"] == "test"
    pods[0]["spec"]["containers"][0]["image"] = "swapped@" + OTHER
    with pytest.raises(ValueError, match="selected test"):
        qualify()


@pytest.mark.parametrize("path,field,value", [
    ("job.metadata", "name", "old"), ("job.metadata", "namespace", "other"),
    ("job.metadata", "labels", {}), ("job.metadata", "deletionTimestamp", "deleting"),
    ("job.status", "active", 1), ("job.status", "succeeded", 2),
    ("job.status", "conditions", [{"type": "SuccessCriteriaMet", "status": "True"}]),
    ("job.status", "conditions", [{"type": kind, "status": "True"} for kind in ("Failed", "Complete")]),
    ("pod.metadata", "namespace", "other"), ("pod.metadata", "uid", ""),
    ("pod.metadata.ownerReferences.0", "uid", "prior-job"), ("pod.metadata.ownerReferences.0", "kind", "ReplicaSet"),
    ("pod.spec.containers.0", "args", ["skip"]), ("pod.status", "phase", "Running"),
    ("pod.status.containerStatuses.0", "imageID", "containerd://" + OTHER),
    ("pod.status.containerStatuses.0.state.terminated", "exitCode", False),
    ("pod.status.containerStatuses.0.state.terminated", "exitCode", 137),
    ("pod.status.containerStatuses.1", "name", "test"),
])
def test_missing_mismatched_and_ambiguous_qualification_is_refused(resources, path, field, value):
    job, pods = resources
    target = {"job": job, "pod": pods[0]}
    for part in path.split("."):
        target = target[int(part) if part.isdigit() else part]
    target[field] = value
    with pytest.raises(ValueError):
        qualify()


@pytest.mark.parametrize("field", ["plan_sha256", "stage_sha256"])
def test_partial_site_binding_stops_before_readback(monkeypatch, field):
    monkeypatch.setattr(promotion, "client", lambda _: pytest.fail("partial binding reached the registry"))
    with pytest.raises(ValueError, match="both the plan and staging record"):
        promotion.qualify(SITE, RECEIPT, CATALOG, JOB, **{field: "a" * 64})


def test_invalid_job_argument_stops_before_registry_and_kubectl(monkeypatch):
    monkeypatch.setattr(promotion, "client", lambda _: pytest.fail("invalid name must not contact the registry"))
    with pytest.raises(ValueError, match="Job name"):
        promotion.qualify(SITE, RECEIPT, CATALOG, "--help")
