"""Opt-in, one physical device shared by the two sides of a frozen v2 profile."""

from contextlib import closing
from copy import deepcopy
from dataclasses import replace

import pytest

from local_platform.cluster_execution import AttemptStore
from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced, ClusterUnavailable
from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution import gpu_placement
from scripts.dev import check_gpu_pair as check
from tests.cluster_execution import test_gpu_grants as grants
from tests.cluster_execution import test_gpu_pair_preflight as preflight, test_profile_v2 as profiles

candidate, rig = preflight.candidate, profiles.rig
MODE = "paired-time-slicing"


def shared(document, reserve=4096):
    result = deepcopy(document)
    result["gpu_class"].update(sharing=MODE, resource_name=check.SHARED, reserve_mib=reserve)
    return result


def test_existing_exclusive_profile_keeps_its_previous_identity_and_placement(candidate):
    _, _, document = candidate
    original = ClusterProfile.from_dict(document)
    assert original.sha256 == "afa7577c11f8a3875ec13d9b8675d5bc71041b5618b6fa5b993657056ccde269"
    assert "reserve_mib" not in original.snapshot()["gpu_class"]
    assert gpu_placement.physical_gpu_slots(original) == gpu_placement.exclusive_gpu_slots(original) == 2
    assert original.gpu_class.node_selector[check.MODE] == "exclusive"
    profile = ClusterProfile.from_dict(shared(document))
    assert profile.sha256 != original.sha256
    assert profile.sha256 != ClusterProfile.from_dict(shared(document, 4095)).sha256
    frozen = profile.snapshot()
    assert frozen["gpu_class"]["reserve_mib"] == 4096
    assert frozen["gpu_class"]["node_selector"][check.MODE] == MODE
    assert frozen["gpu_class"]["node_selector"]["nvidia.com/gpu.count"] == "1"
    assert ClusterProfile.from_dict(frozen, frozen_snapshot=True).sha256 == profile.sha256
    assert gpu_placement.physical_gpu_slots(profile) == 1
    assert gpu_placement.exclusive_gpu_slots(profile) == 0
    with pytest.raises(ValueError):
        check.inspect_pair(candidate[0], candidate[1], frozen, 4096)


@pytest.mark.parametrize("update", [
    {"sharing": "exclusive"}, {"resource_name": check.GPU}, {"resource_name": "other/gpu.shared"},
    {"reserve_mib": None}, {"reserve_mib": True}, {"reserve_mib": 0}, {"reserve_mib": 4097},
    {"product": "fixture-SHARED"}, {"homogeneous": False},
    {"node_selector": {check.MODE: "exclusive"}}, {"node_selector": {"nvidia.com/gpu.count": "2"}},
])
def test_rejects_inconsistent_shared_profile(candidate, update):
    document = shared(candidate[2])
    document["gpu_class"].update(update)
    with pytest.raises(ValueError):
        ClusterProfile.from_dict(document)


def test_single_worker_and_cpu_companions_cannot_enter_the_shared_pool(candidate, rig):
    document = profiles.cpu_profile(rig.profile)
    document.update(gpu_class=candidate[2]["gpu_class"])
    document["resources"]["gpu_memory_mib"] = 1024
    with pytest.raises(ValueError, match="two GPU consumers"):
        ClusterProfile.from_dict(shared(document))
    one_sided = profiles.maniskill_profile_document(rig, "maniskill-ppo", "maniskill-ppo.AnymalC-Reach-v1.pd_joint_delta_pos")
    with pytest.raises(ValueError, match="two GPU consumers"):
        ClusterProfile.from_dict(shared(one_sided))
    single = ClusterProfile.from_dict(document)
    assert gpu_placement.physical_gpu_slots(single) == 1
    legacy = dict(id="legacy", image=single.image, handlers=list(single.handlers),
                  resources=single.resources.to_dict(), gpu_class=shared(candidate[2])["gpu_class"])
    legacy["gpu_class"].update(name="legacy", node_selector=ClusterProfile.from_dict(shared(candidate[2])).gpu_class.node_selector)
    with pytest.raises(ValueError, match="two GPU consumers"):
        ClusterProfile.from_dict(legacy)


@pytest.mark.parametrize("section, key, value", [
    ("labels", "nvidia.com/gpu.count", "2"), ("labels", "nvidia.com/gpu.memory", "20479"),
    ("labels", "nvidia.com/gpu.memory", "20_480"), ("labels", "nvidia.com/gpu.memory", 20480),
    ("labels", "nvidia.com/gpu.replicas", "3"), ("labels", "nvidia.com/gpu.sharing-strategy", "mps"),
    ("labels", "nvidia.com/mig.strategy", "mixed"), ("labels", check.MODE, "exclusive"),
    ("capacity", check.GPU, "1"), ("allocatable", check.GPU, "1"),
    ("allocatable", "nvidia.com/mig-2g.10gb", "1"), ("capacity", check.SHARED, "4"),
    ("allocatable", check.SHARED, "3"),
])
def test_node_cannot_mix_devices_or_represent_another_sharing_mode(candidate, section, key, value):
    node, _, document = candidate
    gpu = ClusterProfile.from_dict(shared(document)).gpu_class
    assert gpu_placement.allocatable_gpus(node, gpu) == 1
    values = node["metadata"]["labels"] if section == "labels" else node["status"][section]
    values[key] = value
    with pytest.raises(ValueError):
        gpu_placement.allocatable_gpus(node, gpu)


@pytest.mark.parametrize("available", ["0", "1"])
def test_one_unhealthy_replica_prevents_admission(candidate, available):
    node, _, document = candidate
    gpu = ClusterProfile.from_dict(shared(document)).gpu_class
    node["status"]["allocatable"][check.SHARED] = available
    assert gpu_placement.allocatable_gpus(node, gpu) == 0


def profile_for(document, role):
    doc = shared(document)
    if role == "policy":
        checkpoint = "robodojo-pi05-seed0"
        doc.update(id=checkpoint, source_artifact={**doc["model_artifact"],
            "layout": "robodojo-native/assets-stack-bowls-seed0", "file_count": 274, "expanded_bytes": 464945233})
        doc["topology"] = {"kind": "simulator-policy", "adapter": "pi05-robodojo", "checkpoint_id": checkpoint,
                           "policy_image": doc["topology"]["simulator_image"],
                           "policy_resources": doc["topology"]["simulator_resources"]}
    return ClusterProfile.from_dict(doc)


def pair_evidence(profile, role, card=grants.CARD):
    proof = grants.evidence(card, image=profile.image, cpu=4, ram=16384)
    proof[role] = grants.evidence(card, image=profile.policy["topology"][role + "_image"], cpu=2, ram=8192)
    return proof


def shared_attempt(profile, requirements):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA

    payload = {"schema": OBJECT_SCHEMA, "source_inputs": {"layout": profile.source_artifact["layout"]}}
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "image_digest": profile.image,
                "requirements": requirements, "callback_url": "https://api/internal/v1", "payload": payload}
    return {"envelope": envelope, "attempt_id": "attempt-shared", "job_name": "sim-pair", "request_sha256": "f"*64}


@pytest.mark.parametrize("group, index, name, change", [
    ("containers", 0, "execution-ipc", {"subPath": "other"}),
    ("containers", 1, "execution-ipc", {"subPathExpr": "$(POD_NAME)"}),
    ("containers", 1, "execution-ipc", {"mountPropagation": "HostToContainer"}),
    ("containers", 0, "execution-ipc", {"readOnly": True}),
    ("initContainers", 0, "execution-inputs", {"subPathExpr": "$(POD_NAME)"}),
])
def test_reject_redirected_worker_peer_and_staging_mounts(rig, candidate, monkeypatch, group, index, name, change):
    profile = profile_for(candidate[2], "policy")
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                         callback_url="https://api/internal/v1")
    attempt = shared_attempt(profile, candidate[2]["resources"])
    monkeypatch.setattr(rig.store, "manifest", lambda key: None)
    submitted = rig.executor._manifest(attempt)
    monkeypatch.setattr(rig.store, "manifest", lambda key: submitted)
    pod = deepcopy(submitted["spec"]["template"])
    mounts = pod["spec"][group][index]["volumeMounts"]
    mount, = (m for m in mounts if m["name"] == name)
    mount.pop("readOnly", None)
    rig.executor._validate_pod_spec(attempt, pod)
    mount.update(subPath="", subPathExpr="", readOnly=False, mountPropagation="None")
    rig.executor._validate_pod_spec(attempt, pod)
    mount.update(change)
    with pytest.raises(AttemptFenced, match="storage"):
        rig.executor._validate_pod_spec(attempt, pod)


@pytest.mark.parametrize("state", ["cordoned", "offline", "deleting"])
def test_drained_node_restarting_its_plugin_does_not_block_a_healthy_pair(rig, candidate, monkeypatch, state):
    node, _, doc = candidate
    profile = profile_for(doc, "policy")
    node["metadata"].update(name="one", uid="n1")
    rolling = deepcopy(node)
    rolling["metadata"].update(name="two", uid="n2")
    rolling["status"]["capacity"].pop(check.SHARED)
    if state == "cordoned":
        rolling["spec"] = {"unschedulable": True}
    elif state == "offline":
        rolling["status"]["conditions"] = [{"type": "Ready", "status": "False"}]
    else:
        rolling["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
    nodes = [rolling, node]
    monkeypatch.setattr(rig.client, "list_nodes", lambda **kwargs: nodes)
    rig.executor._validate_gpu_nodes(profile)
    rig.executor._validate_gpu_nodes(profile, assigned_node="one")
    with pytest.raises(ClusterUnavailable):
        rig.executor._validate_gpu_nodes(profile, assigned_node="two")
    nodes.pop()
    with pytest.raises(ClusterUnavailable):
        rig.executor._validate_gpu_nodes(profile)

    # On return to service the inconsistent advertisement must block new assignments again.
    nodes.append(node)
    rolling["spec"] = {}
    rolling["metadata"].pop("deletionTimestamp", None)
    rolling["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
    with pytest.raises(ClusterUnavailable):
        rig.executor._validate_gpu_nodes(profile)


@pytest.mark.parametrize("role", ["policy", "simulator"])
def test_render_and_readback_freeze_two_shared_units_but_no_initializer_device(rig, candidate, role, monkeypatch):
    from local_platform.cluster_execution.service import ClusterService

    node, _, doc = candidate
    profile = profile_for(doc, role)
    node["metadata"]["name"] = "one"
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                         callback_url="https://api/internal/v1")
    monkeypatch.setattr(rig.client, "list_nodes", lambda **kwargs: [node])
    monkeypatch.setattr(rig.store, "manifest", lambda key: None)
    assert ClusterService(rig.executor).snapshot()["gpu_policy"] == "paired_time_slicing"
    rig.executor._validate_gpu_nodes(profile)
    rig.executor._validate_gpu_nodes(profile, assigned_node="one")
    with pytest.raises(ClusterUnavailable):
        rig.executor._validate_gpu_nodes(profile, assigned_node="two")
    node["status"]["allocatable"][check.SHARED] = "1"
    with pytest.raises(ClusterUnavailable, match="both replicas"):
        rig.executor._validate_gpu_nodes(profile, assigned_node="one")
    attempt = shared_attempt(profile, doc["resources"])
    pod = rig.executor._manifest(attempt)["spec"]["template"]
    spec = pod["spec"]
    assert spec["nodeSelector"][check.MODE] == MODE
    assert [c["name"] for c in spec["containers"]] == ["worker", role]
    for kind in ("requests", "limits"):
        assert len(spec["initContainers"]) == 1
        assert not (set(spec["initContainers"][0]["resources"][kind]) & {check.GPU, check.SHARED})
        for container in spec["containers"]:
            amounts = container["resources"][kind]
            assert amounts[check.SHARED] == "1" and check.GPU not in amounts
    rig.executor._validate_pod_spec(attempt, pod)
    # API-injected defaults may repeat the Pod identity, never override it.
    enriched = deepcopy(pod)
    enriched["spec"]["shareProcessNamespace"] = False
    for part in (*enriched["spec"]["containers"], *enriched["spec"]["initContainers"]):
        part["securityContext"] = dict(part["securityContext"], privileged=False,
                                       runAsUser=profile.run_as_user, runAsGroup=profile.run_as_group)
    rig.executor._validate_pod_spec(attempt, enriched)
    for kind, section, idx, resource in (("requests", "containers", 0, check.GPU),
                                          ("limits", "containers", 1, check.SHARED),
                                          ("limits", "initContainers", 0, check.SHARED)):
        tampered = deepcopy(pod)
        tampered["spec"][section][idx]["resources"][kind][resource] = "2"
        with pytest.raises(AttemptFenced, match="resources"):
            rig.executor._validate_pod_spec(attempt, tampered)

    for section, idx, change in (("containers", 0, {"runAsGroup": 0}),
                                 ("containers", 1, {"runAsUser": 0}),
                                 ("initContainers", 0, {"privileged": True}),
                                 ("containers", 1, {"capabilities": {"drop": ["ALL"], "add": ["SYS_ADMIN"]}})):
        different = deepcopy(enriched)
        different["spec"][section][idx]["securityContext"].update(change)
        with pytest.raises(AttemptFenced):
            rig.executor._validate_pod_spec(attempt, different)

    different = deepcopy(pod)
    different["spec"]["shareProcessNamespace"] = True
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, different)
    different = deepcopy(pod)
    different["spec"]["containers"][0]["volumeDevices"] = [{"devicePath": "/dev/test", "name": "extra"}]
    with pytest.raises(AttemptFenced):
        rig.executor._validate_pod_spec(attempt, different)


@pytest.mark.parametrize("role", ["policy", "simulator"])
def test_bootstrap_cannot_invent_one_card_or_add_free_readings(rig, candidate, role):
    profile = profile_for(candidate[2], role)
    request = grants.prepared(rig.store, "paired", profile)
    for side in ("worker", role):
        for fault in ("short", "different", "too-small", "too-large", "total", "image"):
            data = pair_evidence(profile, role)
            part = data if side == "worker" else data[role]
            gpu = part["gpu_devices"][0]
            if fault == "short":
                for item in (data, data[role]):
                    item["cuda_visible_uuids"][0] = item["gpu_devices"][0]["uuid"] = "GPU-abc"
            elif fault == "different":
                part["cuda_visible_uuids"][0] = gpu["uuid"] = grants.OTHER
            elif fault == "too-small":
                gpu["memory_free_mib"] = 20479
            elif fault == "too-large":
                gpu["memory_free_mib"] = 25000
            elif fault == "total":
                gpu["memory_total_mib"] -= 1
            else:
                part["image_digest"] = "other"
            with pytest.raises(AttemptFenced):
                grants.grant(rig.store, request, data)
            assert rig.store.get(request[0])["bootstrap"] is None
    data = pair_evidence(profile, role)
    data[role]["gpu_devices"][0]["memory_free_mib"] = 20480
    assert grants.grant(rig.store, request, data)["accepted"]
    assert grants.grant(rig.store, request, data)["accepted"]
    data[role]["gpu_devices"][0]["memory_free_mib"] += 1
    with pytest.raises(AttemptFenced, match="replay"):
        grants.grant(rig.store, request, data)


@pytest.mark.parametrize("end", ["succeeded", "failed", "cancel"])
def test_grant_excludes_other_attempts_through_restart_and_partial_exit(tmp_path, candidate, end):
    profile = profile_for(candidate[2], "simulator")
    data = pair_evidence(profile, "simulator")
    with closing(AttemptStore(tmp_path)) as store:
        key, auth = first = grants.prepared(store, "paired", profile)
        later = grants.prepared(store, "later", profile)
        assert grants.grant(store, first, data)["accepted"]
        with pytest.raises(AttemptFenced, match="GPU"):
            grants.grant(store, later, data)
        other = grants.prepared(store, "other", profile)
        assert grants.grant(store, other, pair_evidence(profile, "simulator", grants.OTHER))["accepted"]
        if end == "cancel":
            store.cancel(key)
        else:
            result = {"status": end, "cleanup_complete": True, "bootstrap": data}
            assert store.publish(key, result=result, **auth)["result"] == result
    with closing(AttemptStore(tmp_path)) as store:
        exited = {"name": "worker", "state": {"terminated": {"exitCode": 0}}}
        pod = {"metadata": {"name": "paired", "uid": auth["pod_uid"]},
               "spec": {"containers": [{"name": "worker"}, {"name": "simulator"}]},
               "status": {"phase": "Succeeded", "containerStatuses": [exited]}}
        assert not store.observe_pod(key, pod)
        with pytest.raises(AttemptConflict):
            store.mark_reclaimed(key)
        with pytest.raises(AttemptFenced, match="GPU"):
            grants.grant(store, later, pair_evidence(profile, "simulator", grants.CARD.upper()))
        pod["status"]["containerStatuses"].append({**exited, "name": "simulator"})
        assert store.observe_pod(key, pod)
        with pytest.raises(AttemptFenced, match="GPU"):
            grants.grant(store, later, data)
        store.mark_reclaimed(key)
        assert grants.grant(store, later, data)["accepted"]
