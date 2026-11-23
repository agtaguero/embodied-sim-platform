"""Exercise trusted profile v2 through admission, Job creation and worker grant."""

from copy import deepcopy
from dataclasses import replace

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.models import AttemptFenced, ClusterUnavailable, validate_envelope
from tests.cluster_execution import test_executor as cluster

from tests.cluster_execution import test_postgres_tasks as pg
from tests.cluster_execution.sealed_result import sealed_probe_result

rig = cluster.rig
controllers = pg.controllers
base_rig = cluster.rig


def cpu_profile(base):
    return {
        "schema": "sim-platform-profile.v2",
        "id": base.id,
        "image": base.image,
        "handlers": list(base.handlers),
        "resources": base.resources.to_dict(),
        "topology": "single-worker",
        "identity": {"run_as_user": 1000, "run_as_group": 1000, "fs_group": 1000},
        "budgets": {
            "queue_wait_seconds": 7,
            "startup_seconds": 12,
            "wall_seconds": 16,
            "termination_seconds": 4,
            "finalize_seconds": 6,
        },
        "placement": {
            "nodeSelector": {"pool": "cpu"},
            "tolerations": [{"key": "sim-batch", "operator": "Exists", "effect": "NoSchedule"}],
            "affinity": {
                "nodeAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": {
                        "nodeSelectorTerms": [
                            {"matchExpressions": [{"key": "pool", "operator": "In", "values": ["cpu"]}]}
                        ]
                    }
                }
            },
            "priorityClassName": "sim-batch",
            "runtimeClassName": "sim-runc",
        },
    }


def test_frozen_placement_and_budgets_reach_the_real_worker_grant_path(rig):
    document = cpu_profile(rig.profile)
    profile = ClusterProfile.from_dict(document)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile})
    for kind, name in (("priorityclasses", "sim-batch"), ("runtimeclasses", "sim-runc")):
        rig.kube.objects[kind] = {name: {"metadata": {"name": name}, "preemptionPolicy": "Never"}}
    attempt = cluster.submit(rig)
    envelope = validate_envelope(attempt["envelope"])
    assert envelope["deadline_seconds"] == 16 and envelope["profile_sha256"] == profile.sha256
    assert envelope["profile_snapshot"]["budgets"] == document["budgets"]
    job = rig.kube.objects["jobs"][attempt["job_name"]]
    assert job["spec"]["activeDeadlineSeconds"] == 32
    spec = job["spec"]["template"]["spec"]
    for key, val in document["placement"].items():
        assert spec[key] == val
    assert spec["preemptionPolicy"] == "Never" and spec["terminationGracePeriodSeconds"] == 4
    assert spec["securityContext"] == {"runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000}
    changed = deepcopy(document)
    changed["budgets"]["finalize_seconds"] += 1
    replacement = ClusterProfile.from_dict(changed)
    assert replacement.sha256 != profile.sha256
    rig.executor.configuration = replace(rig.config, profiles={profile.id: replacement})
    pod = rig.kube.pod(job)
    pod["spec"]["tolerations"].append(
        {"key": "node.kubernetes.io/not-ready", "effect": "NoExecute", "operator": "Exists", "tolerationSeconds": 300}
    )
    rig.executor._validate_pod_spec(attempt, pod)
    pod["spec"]["tolerations"].append({"key": "other", "effect": "NoSchedule", "operator": "Exists"})
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, pod)
    pod["spec"]["tolerations"].pop()
    assert cluster.start(rig, attempt, pod=pod)[0]["state"] == "running"
    envelope["profile_snapshot"]["placement"]["nodeSelector"]["pool"] = "elsewhere"
    with pytest.raises(ValueError, match="differs"):
        validate_envelope(envelope)


def test_class_and_unknown_field_rejections(rig):
    document = cpu_profile(rig.profile)
    for parent, key, val in (
        ("placement", "schedulerName", "other"),
        ("placement", "priorityClassName", None),
        ("budgets", "startup_seconds", True),
        ("identity", "fs_group", -1),
    ):
        changed = deepcopy(document)
        changed[parent][key] = val
        with pytest.raises(ValueError):
            ClusterProfile.from_dict(changed)
    profile = ClusterProfile.from_dict(document)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile})
    rig.kube.objects["priorityclasses"] = {"sim-batch": {"preemptionPolicy": "PreemptLowerPriority"}}
    with pytest.raises(ClusterUnavailable, match="Never"):
        cluster.submit(rig)
    assert not rig.kube.objects["jobs"]


def test_postgres_deadlines_use_each_frozen_profile_stage(controllers):
    first, second = controllers
    document = cpu_profile(first.profile)
    document["placement"] = {"priorityClassName": "sim-batch"}
    first.kube.objects["priorityclasses"] = {"sim-batch": {"preemptionPolicy": "Never"}}
    profile = ClusterProfile.from_dict(document)
    for controller in controllers:
        controller.executor.configuration = replace(controller.config, profiles={profile.id: profile})
    task, attempt, auth, pod = pg.running(controllers)

    def remaining(column):
        assert column in {"queue_deadline_at", "startup_deadline_at", "run_deadline_at", "finalize_deadline_at"}
        return first.store.db.execute(
            "SELECT extract(epoch FROM " + column + "-clock_timestamp()) FROM tasks WHERE id=%s", (task["id"],)
        ).fetchone()[0]

    assert 0 < remaining("queue_deadline_at") <= 7
    assert 0 < remaining("startup_deadline_at") <= 12
    assert 0 < remaining("run_deadline_at") <= 16
    result = sealed_probe_result(first.config, attempt)
    first.executor.publish(attempt["attempt_id"], result=result, **auth)
    assert 0 < remaining("finalize_deadline_at") <= 6
    pg.worker_finished(second, attempt, pod)
    assert second.executor.reconcile(attempt["attempt_id"])["cleanup_complete"]
