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


@pytest.mark.parametrize("adapter", ["pi05-libero", "groot17-libero10", "oft-libero10"])
def test_paired_profile_reserves_and_fences_each_container(rig, adapter):
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.cluster_execution.protocol import AttemptProtocol

    document = cpu_profile(rig.profile)
    image = "bench/libero@sha256:" + "b" * 64
    resource = {"cpu_slots": 6, "memory_mib": 28672, "gpu_memory_mib": 20480, "ephemeral_storage_mib": 32768}
    simulator = {"cpu_slots": 2, "memory_mib": 4096, "gpu_memory_mib": 0, "ephemeral_storage_mib": 5120}
    ref = {"ref": "artifact://default/2ad5a680-5754-43ca-b30a-60887204bd24@1", "sha256": "d" * 64}
    document.update(resources=resource, handlers=["service.native"], qualification={"vla": {"algorithms": [adapter]}},
                    model_artifact=ref, source_artifact={**ref, "layout": "libero-native/libero-vla-default.v1",
                    "file_count": 10, "expanded_bytes": 100}, gpu_class={"product": "fixture", "memory_mib": 24000},
                    topology={"kind": "policy-simulator", "adapter": adapter, "simulator_image": image,
                              "simulator_resources": simulator})
    profile = ClusterProfile.from_dict(document)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(),
        artifact_backend="s3", callback_url="https://api/internal/v1", callback_ca_config_map="callback-ca")
    rig.executor.object_ca_config_map = "private-object-ca"
    payload = {"schema": OBJECT_SCHEMA, "source_inputs": {"layout": document["source_artifact"]["layout"]}}
    env = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "requirements": resource,
           "callback_url": "https://api/internal/v1", "payload": payload, "image_digest": profile.image}
    attempt = {"envelope": env, "attempt_id": "attempt-pair", "job_name": "sim-pair", "request_sha256": "f" * 64}
    # The store normally freezes the first manifest during dispatch.
    from unittest.mock import patch
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
        primary, companion = pod["spec"]["containers"]
        assert not {"SSL_CERT_FILE", "SIM_PLATFORM_CONTROLLER_CA"} & {v["name"] for v in companion["env"]}
        assert not {"object-ca", "callback-ca"} & {m["name"] for m in companion["volumeMounts"]}
        for transfer in (primary, pod["spec"]["initContainers"][0]):
            paths = {m["name"]: m["mountPath"] for m in transfer["volumeMounts"] if m.get("readOnly")}
            env = {item["name"]: item.get("value") for item in transfer["env"]}
            assert env["SSL_CERT_FILE"] == paths["object-ca"] + "/ca.crt"
            assert env["SIM_PLATFORM_CONTROLLER_CA"] == paths["callback-ca"] + "/ca.crt"
            assert paths["object-ca"] != paths["callback-ca"]
            assert "SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE" not in env
        trust = next(v for v in pod["spec"]["volumes"] if v["name"] == "object-ca")
        assert trust["configMap"] == {"name": "private-object-ca", "items": [{"key": "ca.crt", "path": "ca.crt"}]}
        assert primary["resources"]["requests"] == {"cpu": "4", "memory": "24576Mi", "nvidia.com/gpu": "1",
                                                    "ephemeral-storage": "27648Mi"}
        assert companion["resources"]["limits"] == {"cpu": "2", "memory": "4096Mi", "ephemeral-storage": "5120Mi"}
        assert companion["image"] == image
        assert all("secretKeyRef" not in v.get("valueFrom", {}) for v in companion["env"])
        assert all(m.get("subPath") for m in companion["volumeMounts"] if m["name"] == "execution-inputs")
        companion["resources"]["limits"]["nvidia.com/gpu"] = "1"
        with pytest.raises(AttemptFenced, match="resources"):
            rig.executor._validate_pod_spec(attempt, pod)
    gpu = {"uuid": "GPU-10203040-abcd-4567-8000-0123456789ab", "memory_total_mib": 24000, "memory_free_mib": 23000}
    evidence = {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 4, "cpu_quota_slots": 4,
                "memory_limit_mib": 24576, "gpu_devices": [gpu], "cuda_visible_uuids": [gpu["uuid"]],
                "image_digest": profile.image}
    with pytest.raises(AttemptFenced, match="bootstrap"):
        AttemptProtocol._validate_evidence(attempt, evidence)
    evidence["simulator"] = {**evidence, "cpu_slots": 2, "cpu_quota_slots": 2, "memory_limit_mib": 4096,
                             "gpu_devices": [], "cuda_visible_uuids": [], "image_digest": image}
    AttemptProtocol._validate_evidence(attempt, evidence)
    evidence["simulator"]["gpu_devices"] = [gpu]
    with pytest.raises(AttemptFenced, match="device count"):
        AttemptProtocol._validate_evidence(attempt, evidence)
    for changed in ({"adapter": "robotwin"}, {"simulator_image": profile.image},
                    {"simulator_resources": resource}, {"simulator_resources": {**simulator, "cpu_slots": 6}}):
        with pytest.raises(ValueError):
            ClusterProfile.from_dict({**document, "topology": {**document["topology"], **changed}})


def test_reclamation_waits_for_both_named_exits(rig):
    attempt = cluster.submit(rig)
    pod = rig.kube.pod(rig.kube.objects["jobs"][attempt["job_name"]])
    pod["spec"]["containers"].append({"name": "simulator"})
    pod["status"].update(phase="Failed", containerStatuses=[
        {"name": "worker", "state": {"terminated": {"exitCode": 1, "reason": "Error"}}},
    ])
    assert not rig.store.observe_pod(attempt["attempt_id"], pod)
    pod["status"]["containerStatuses"].append(
        {"name": "simulator", "state": {"terminated": {"exitCode": 0, "reason": "Completed"}}}
    )
    assert rig.store.observe_pod(attempt["attempt_id"], pod)


@pytest.mark.parametrize(("family", "layout"), [
    ("robotwin", "robotwin-native/serial-easy-v4"),
    ("robotwin", "robotwin-native/serial-easy-hard-v4"),
    ("robotwin", "robotwin-native/serial-easy-v4-bundle"),
    ("robotwin", "robotwin-native/serial-easy-hard-v4-bundle"),
    ("robocasa", "robocasa-native/pretrain-v4"),
])
def test_native_policy_scopes_each_card_and_mounts_only_the_model(rig, family, layout):
    from unittest.mock import patch
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.cluster_execution.profile_v2 import policy_vram

    ref = {"ref": "artifact://default/2ad5a680-5754-43ca-b30a-60887204bd24@1", "sha256": "d" * 64}
    peer = {"cpu_slots": 4, "memory_mib": 24576, "gpu_memory_mib": 20480, "ephemeral_storage_mib": 6144}
    aggregate = {"cpu_slots": 8, "memory_mib": 38912, "gpu_memory_mib": 28672, "ephemeral_storage_mib": 40960}
    from local_platform.cluster_execution.paired_peer_source import transport_sha256
    topology = {"kind": "simulator-policy", "adapter": "pi05-" + family,
                "policy_image": "policy/openpi@sha256:" + "b" * 64, "policy_resources": peer}
    if family == "robotwin":
        topology["transport_sha256"] = transport_sha256()
    doc = cpu_profile(rig.profile)
    doc.update(resources=aggregate, topology=topology, handlers=["service.native"], model_artifact=ref,
               qualification={family: {"binding_path": "$model/binding.json", "native_source": "native-source",
                                           "native_python": "bench/bin/python", "model_python": "openpi/bin/python"}},
               source_artifact={**ref, "layout": layout, "file_count": 20, "expanded_bytes": 800},
               gpu_class={"product": "fixture", "memory_mib": 24564})
    profile = ClusterProfile.from_dict(doc)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(),
                                         artifact_backend="s3", callback_url="https://api/internal/v1")
    payload = {"schema": OBJECT_SCHEMA, "source_inputs": {"layout": doc["source_artifact"]["layout"]}}
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "requirements": aggregate,
                "callback_url": "https://api/internal/v1", "payload": payload, "image_digest": profile.image}
    attempt = {"envelope": envelope, "attempt_id": "attempt-pair", "job_name": "sim-pair", "request_sha256": "f"*64}
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
    sim, policy = pod["spec"]["containers"]
    if family == "robotwin":
        scene = [m for m in sim["volumeMounts"] if m["mountPath"].endswith("/assets/background_texture")]
        assert bool(scene) == (layout == "robotwin-native/serial-easy-hard-v4")
        if layout.endswith("-bundle"):
            assets = [m for m in sim["volumeMounts"] if "/robotwin-source/assets" in m["mountPath"]]
            assert len(assets) == 1 and assets[0]["mountPath"].endswith("/robotwin-source/assets")
            assert assets[0]["readOnly"] and assets[0]["subPath"] == "source/assets"
            assert not any("/robotwin-source/assets" in m["mountPath"] for m in policy["volumeMounts"])
        if scene:
            assert scene[0]["readOnly"] and scene[0]["subPath"] == "source/background_texture"
    assert sim["resources"]["requests"]["nvidia.com/gpu"] == policy["resources"]["requests"]["nvidia.com/gpu"] == "1"
    for container in (sim, policy):
        assert {"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT", "value": "1"} in container["env"]
    assert policy["name"] == "policy" and policy["image"] == topology["policy_image"]
    if family == "robocasa":
        assert policy["command"][1:] == ["-m", "local_platform.robocasa_execution.paired"]
        from local_platform.cluster_execution.artifact_store import source_layout
        mounts = [m for m in sim["volumeMounts"] if m.get("subPath", "").startswith("source/")]
        expected = source_layout.mount_paths(*source_layout.registration(layout))
        assert len(mounts) == len(expected) == 3
        assert {m["subPath"]: m["mountPath"] for m in mounts} == {
            "source/" + area: "/app/" + path for area, path in expected.items()}
        assert all(m["readOnly"] and m["name"] == "execution-inputs" for m in mounts)
        with pytest.raises(ValueError, match="frozen adapter"):
            ClusterProfile.from_dict({**doc, "qualification": {"robotwin": doc["qualification"][family]}})
    assert not any("valueFrom" in var and "secretKeyRef" in var["valueFrom"] for var in policy["env"])
    assert [m.get("subPath") for m in policy["volumeMounts"] if m["name"] == "execution-inputs"] == ["model"]
    assert all(m["name"] != "execution-outputs" for m in policy["volumeMounts"])
    assert policy_vram(aggregate, topology) == peer["gpu_memory_mib"]
    def evidence(uuid, image, ram):
        device = {"uuid": uuid, "memory_total_mib": 24564, "memory_free_mib": 22500}
        return {"schema": "sim-platform-bootstrap.v1", "cpu_slots": 4, "cpu_quota_slots": 4,
                "memory_limit_mib": ram, "gpu_devices": [device], "cuda_visible_uuids": [uuid], "image_digest": image}
    card, other = "GPU-10203040-abcd-4567-8000-0123456789ab", "GPU-66778899-1234-abcd-8001-102030405060"
    sim_evidence = evidence(card, profile.image, 14336)
    sim_evidence["policy"] = evidence(other, topology["policy_image"], 24576)
    AttemptProtocol._validate_evidence(attempt, sim_evidence)
    sim_evidence["policy"] = evidence(card, topology["policy_image"], 24576)
    with pytest.raises(AttemptFenced, match="disjoint"):
        AttemptProtocol._validate_evidence(attempt, sim_evidence)
    with pytest.raises(ValueError):
        ClusterProfile.from_dict({**doc, "resources": {**aggregate, "gpu_memory_mib": 20480}})


def simpler_profile_document(rig, checkpoint):
    from local_platform.cluster_execution.artifact_store.simpler_inputs import LAYOUT

    doc = cpu_profile(next(iter(rig.config.profiles.values())))
    ref = {"ref": "artifact://default/00000000-0000-4000-8000-000000000001@1", "sha256": "c" * 64}
    peer = {"cpu_slots": 2, "memory_mib": 8192, "gpu_memory_mib": 4096, "ephemeral_storage_mib": 2048}
    topology = {"kind": "policy-simulator", "adapter": "octo-simpler", "checkpoint_id": checkpoint,
                "simulator_image": "registry/simpler@sha256:" + "b" * 64, "simulator_resources": peer}
    doc.update(id=checkpoint, topology=topology, model_artifact=ref, handlers=["service.native", "service.native_preflight"],
               source_artifact={**ref, "layout": LAYOUT, "file_count": 599, "expanded_bytes": 324975718},
               resources={"cpu_slots": 6, "memory_mib": 24576, "gpu_memory_mib": 16384, "ephemeral_storage_mib": 8192},
               gpu_class={"product": "fixture", "memory_mib": 24564})
    return doc


def test_paired_capacity_charges_one_odd_request_once_and_preserves_pairs_under_a_site_cap(rig):
    from scripts.dev.configure_cluster_pools import capacity_plan

    doc = simpler_profile_document(rig, "octo-small")
    doc["placement"] = {"nodeSelector": {"pool": "pair"}, "priorityClassName": "batch"}
    doc["resources"].update(cpu_slots=5, memory_mib=24577, ephemeral_storage_mib=8193)
    pair = ClusterProfile.from_dict(doc)
    gpu = replace(pair.gpu_class, node_selector={**pair.gpu_class.node_selector, "pool": "single"})
    single = replace(rig.profile, resources=cluster.Resources(1, 512, 4096, 1024), gpu_class=gpu)

    def host(name, profile, devices):
        return {
            "metadata": {"name": name, "uid": name, "labels": {
                **profile.gpu_class.node_selector, "nvidia.com/gpu.memory": "24576",
                "nvidia.com/gpu.count": str(devices)}},
            "status": {"capacity": {"nvidia.com/gpu": str(devices)}, "conditions": [
                {"type": "Ready", "status": "True"}], "allocatable": {"nvidia.com/gpu": str(devices),
                "cpu": "5", "memory": "24577Mi", "ephemeral-storage": "8193Mi", "pods": "1"}},
        }

    only = host("pair", pair, 2)
    assert capacity_plan([only], [pair], 0, 0)["active_capacity"]["gpu"] == 2
    assert capacity_plan([only], [pair], 0, 0, reserve_pods=1)["active_capacity"]["gpu"] == 0
    for first, second in [("a", "b"), ("b", "a")]:
        nodes = [host(first, single, 1), host(second, pair, 2)]
        for limit in (1, 2, 3):
            result = capacity_plan(nodes, [single, pair], 0, 0, max_gpu_slots=limit)
            assert result["active_capacity"] == {"cpu": 0, "gpu": limit}
            assert bool(result["gpu_profiles"][pair.id]["blocked_by"]) == (limit < 2)
            assert result["gpu_profiles"][single.id]["blocked_by"] is None
        budget = nodes[1]["status"]["allocatable"]
        budget.update(cpu="8", memory="32Gi", **{"ephemeral-storage": "12Gi"})
        assert capacity_plan(nodes, [single, pair], 0, 0, max_gpu_slots=2)["active_capacity"]["gpu"] == 2


def test_exact_mixed_node_capacity_does_not_round_a_third_slot_into_another_half_pair(rig):
    from scripts.dev.configure_cluster_pools import capacity_plan

    doc = simpler_profile_document(rig, "octo-small")
    doc["placement"] = {"nodeSelector": {"pool": "mixed"}, "priorityClassName": "batch"}
    pair = ClusterProfile.from_dict(doc)
    single = replace(rig.profile, resources=cluster.Resources(1, 512, 4096, 1024), gpu_class=pair.gpu_class)
    host = {"metadata": {"name": "mix", "uid": "mix", "labels": {
        **pair.gpu_class.node_selector, "nvidia.com/gpu.memory": "24576", "nvidia.com/gpu.count": "3"}},
        "status": {"capacity": {"nvidia.com/gpu": "3"}, "conditions": [{"type": "Ready", "status": "True"}],
                   "allocatable": {"nvidia.com/gpu": "3", "cpu": "7", "memory": "25088Mi", "pods": "3",
                                   "ephemeral-storage": "9Gi"}}}
    assert capacity_plan([host], [single, pair], 0, 0)["active_capacity"]["gpu"] == 3
    assert capacity_plan([host], [single, pair], 0, 0, reserve_pods=2)["active_capacity"]["gpu"] == 1
    assert capacity_plan([host], [pair], 0, 0, reserve_pods=2)["active_capacity"]["gpu"] == 2
    host["status"]["allocatable"]["cpu"] = "6"
    assert capacity_plan([host], [single, pair], 0, 0)["active_capacity"]["gpu"] == 2


def mixed_pool(rig):
    doc = simpler_profile_document(rig, "octo-small")
    doc["placement"] = {"nodeSelector": {"pool": "mixed"}, "priorityClassName": "batch"}
    pair = ClusterProfile.from_dict(doc)
    single = replace(rig.profile, resources=cluster.Resources(1, 512, 4096, 1024), gpu_class=pair.gpu_class)
    node = {"metadata": {"name": "mix", "uid": "mix", "labels": {
        **pair.gpu_class.node_selector, "nvidia.com/gpu.memory": "24576", "nvidia.com/gpu.count": "2"}},
        "status": {"capacity": {"nvidia.com/gpu": "2"}, "conditions": [{"type": "Ready", "status": "True"}],
                   "allocatable": {"nvidia.com/gpu": "2", "cpu": "8", "memory": "32Gi", "pods": "6",
                                   "ephemeral-storage": "16Gi"}}}
    return single, pair, node


def test_one_local_gpu_slot_reserves_a_whole_dual_job_even_on_a_larger_pool(rig):
    from scripts.dev.configure_cluster_pools import capacity_plan

    single, dual, small = mixed_pool(rig)
    # Two singles cannot fit alongside the CPU lane, but a whole dual Pod can.
    single = replace(single, resources=cluster.Resources(4, 512, 4096, 1024))
    cpu = replace(rig.profile, id="cpu", resources=cluster.Resources(1, 512, 0, 1024))
    other = deepcopy(small)
    other["metadata"].update(name="other", uid="other")
    other["status"]["allocatable"]["cpu"] = "10"
    result = capacity_plan([small, other], [single, dual, cpu], 0, 0)
    assert not result["serial_gpu"]
    assert result["gpu_node_slots"] == {"mix": 1, "other": 2}
    assert result["nodes"][0]["cpu_jobs"] == 2
    assert set(result["gpu_node_bindings"][dual.sha256]) == {"mix", "other"}


def test_serial_gpu_reserves_the_worst_whole_pod_and_respects_physical_limits(rig):
    from scripts.dev.configure_cluster_pools import capacity_plan

    single, pair, node = mixed_pool(rig)
    quota = {"pods": "1", "requests.nvidia.com/gpu": "2"}

    def plan(**limits):
        return capacity_plan([node], [single, pair], 0, 0, values={"namespaceQuota": quota}, **limits)

    result = plan()
    assert result["serial_gpu"] and result["active_capacity"] == {"cpu": 0, "gpu": 1}
    assert {r["key"]: r["per_gpu_job"] for r in result["quotas"]} == {"pods": "1", "requests.nvidia.com/gpu": "2"}
    assert all(not r["blocked_by"] for r in result["gpu_profiles"].values())
    assert result["gpu_profiles"][pair.id]["required_slots"] == 2
    for limited in [plan(max_gpu_slots=1), plan(max_gpu_slots=0)]:
        assert not limited["serial_gpu"]
        assert limited["gpu_profiles"][pair.id]["blocked_by"] == "site-or-quota-limit"
    quota["requests.nvidia.com/gpu"] = "1"
    limited = plan()
    assert not limited["serial_gpu"] and not limited["gpu_profiles"][single.id]["blocked_by"]
    assert limited["gpu_profiles"][pair.id]["blocked_by"] == "site-or-quota-limit"

    # The shared CPU budget must still cover a full pair on either eligible node.
    other = deepcopy(node)
    other["metadata"].update(name="other", uid="other")
    cpu = replace(rig.profile, id="cpu")
    result = capacity_plan([node, other], [single, pair, cpu], 0, 0, values={
        "namespaceQuota": {"requests.cpu": "9"},
        "workerQuota": {"priorityClasses": ["batch"], "hard": {"pods": "1"}},
    })
    assert not result["serial_gpu"]
    result = capacity_plan([node, other], [single, pair, cpu], 0, 0,
                           values={"namespaceQuota": {"pods": "2", "requests.cpu": "9"}})
    assert result["serial_gpu"] and result["active_capacity"] == {"cpu": 1, "gpu": 1}
    assert [n["cpu_jobs"] for n in result["nodes"]] == [2, 2]
    assert result["node_capacity_after_gpu_reserve"] == {"cpu": 4, "gpu": 1}
    # The node alone also limits concurrent Pods, independently of a namespace quota.
    assert capacity_plan([node], [single, pair], 0, 0, reserve_pods=5)["serial_gpu"]


@pytest.mark.parametrize("pair_first", [True, False])
def test_calibrated_gpu_lane_dispatches_a_whole_job_until_actual_reclamation(
    controllers, postgres_credentials, tmp_path, monkeypatch, capsys, pair_first,
):
    import json
    import sys
    from scripts.dev import configure_cluster_pools as tool
    from local_platform.cluster_execution.ledger.scheduling import ActivePoolFull

    first, second = controllers
    store = first.store
    single, pair, node = mixed_pool(first)
    config = tmp_path / "mixed.json"
    doc = {"schema": "sim-platform-cluster.v1", "namespace": "tests", "artifact_backend": "s3",
           "callback_url": "https://controller.tests.svc/internal/v1", "volumes": [],
           "profiles": [single.snapshot(), pair.snapshot()]}
    monkeypatch.setattr(tool.subprocess, "check_output", lambda cmd: json.dumps({"items": [node]}))
    monkeypatch.setattr(sys, "argv", ["sizing", "--kubeconfig", "unused", "--config", str(config),
                        "--node-selector", "pool=mixed", "--reserve-cpu", "0", "--reserve-memory-mib", "0",
                        "--apply-to", str(postgres_credentials[0])])

    def size(pods):
        config.write_text(json.dumps({"clusterConfiguration": doc, "namespaceQuota": {"pods": str(pods)}}))
        tool.main()
        return json.loads(capsys.readouterr().out)

    from local_platform.persistence import postgres
    versions = postgres._versions()
    mismatch = versions[:-1] if pair_first else [(1, "0" * 64, "")] + versions[1:]
    with monkeypatch.context() as patch:
        patch.setattr(postgres, "_versions", lambda scope: mismatch)
        with pytest.raises(RuntimeError, match="schema version or migration digest"):
            size(1)
    # The rejected write must not have enabled serial dispatch.
    plan = size(1)
    assert plan["serial_gpu"] and not plan["previous_serial_gpu"]
    assert plan["active_capacity"]["gpu"] == 1
    # Freeze the real two profile shapes. The SQL path does not launch a worker.
    base = first.executor.frozen_request(handler="cpu.probe", payload={}, profile_id=first.profile.id)
    requests = []
    for profile in ([pair, single] if pair_first else [single, pair]):
        request = {**base, "requirements": profile.resources.to_dict(), "profile_id": profile.id,
                   "profile_sha256": profile.sha256, "handler": profile.handlers[0], "image_digest": profile.image,
                   "deadline_seconds": profile.wall_seconds}
        if profile.policy:
            request["profile_snapshot"] = profile.snapshot()
        requests.append(request)
    with store.unit_of_work() as work:
        early, late = [
            work.tasks.accept("default", "team", req["profile_id"], "test", req["profile_id"], req) for req in requests
        ]
    actual = store.db.execute("SELECT execution_pool_slots(spec) FROM tasks ORDER BY source_id").fetchall()
    assert sorted(row[0] for row in actual) == [1, 2]
    attempt = second.store.prepare_queued(first.config.namespace)
    assert attempt["task_id"] == early["id"]
    assert not store.prepare_queued(first.config.namespace)
    with store.unit_of_work() as work, pytest.raises(ActivePoolFull, match="ACTIVE_POOL_FULL"):
        work.scheduler.reserve_active(work.tasks.get(late["id"]))
    # Once CREATE was issued, cancellation by itself cannot release the slot.
    store.submission_started(attempt["attempt_id"])
    store.cancel(attempt["attempt_id"])
    assert not second.store.prepare_queued(first.config.namespace)
    store.mark_reclaimed(attempt["attempt_id"])
    assert second.store.prepare_queued(first.config.namespace)["task_id"] == late["id"]
    restored = size(2)
    assert not restored["serial_gpu"] and restored["previous_serial_gpu"]
    assert restored["active_capacity"]["gpu"] == 2
    assert restored["previous_gpu_profile_digests"] == sorted([single.sha256, pair.sha256])


def test_exclusive_pair_needs_both_allocatable_gpus_on_the_same_node(rig):
    from scripts.dev.configure_cluster_pools import capacity_plan

    doc = simpler_profile_document(rig, "octo-small")
    doc["placement"] = {"nodeSelector": {"pool": "test"}, "priorityClassName": "batch"}
    profile = ClusterProfile.from_dict(doc)
    resource = "nvidia.com/gpu"
    for name in ("a", "b"):
        rig.kube.save("nodes", {"metadata": {"name": name, "labels": {
            **profile.gpu_class.node_selector, "nvidia.com/gpu.memory": "24576", "nvidia.com/gpu.count": "3"}},
            "status": {"capacity": {resource: "3"}, "conditions": [{"type": "Ready", "status": "True"}],
                       "allocatable": {resource: "1", "cpu": "20", "memory": "64Gi", "pods": "4",
                                       "ephemeral-storage": "32Gi"}}})
    nodes = rig.kube.objects["nodes"]
    assert capacity_plan(nodes.values(), [profile], 0, 0)["active_capacity"]["gpu"] == 0
    single = replace(rig.profile, resources=cluster.Resources(1, 512, 4096, 1024), gpu_class=profile.gpu_class)
    assert capacity_plan(nodes.values(), [profile, single], 0, 0)["active_capacity"]["gpu"] == 2
    mixed = capacity_plan(nodes.values(), [profile, single], 0, 0)
    paired = mixed["gpu_profiles"][profile.id]
    assert paired == {"profile_sha256": profile.sha256, "required_slots": 2, "fitting_nodes": [],
                      "blocked_by": "no-fitting-node"}
    assert mixed["gpu_profiles"][single.id]["fitting_nodes"] == ["a", "b"]
    assert not mixed["gpu_profiles"][single.id]["blocked_by"]
    # A large, impossible profile cannot suppress the small one at the node or quota boundary.
    for node in nodes.values():
        node["status"]["allocatable"]["memory"] = "4Gi"
    small = capacity_plan(nodes.values(), [single, profile], 0, 0, values={"namespaceQuota": {"limits.memory": "4Gi"}})
    assert small["active_capacity"] == {"cpu": 0, "gpu": 2}
    assert small["gpu_profiles"][profile.id]["blocked_by"] == "site-or-quota-limit"
    for node in nodes.values():
        node["status"]["allocatable"]["memory"] = "64Gi"
    nodes["b"]["status"]["allocatable"][resource] = "2"
    sized = capacity_plan(reversed(list(nodes.values())), [profile, single], 0, 0)
    assert sized["gpu_profiles"][profile.id]["fitting_nodes"] == ["b"]
    assert not sized["gpu_profiles"][profile.id]["blocked_by"]
    assert sized["active_capacity"] == {"cpu": 0, "gpu": 3}
    for key, limit in [("cpu", "5"), ("memory", "23Gi"), ("ephemeral-storage", "7Gi")]:
        resources = nodes["b"]["status"]["allocatable"]
        nominal = resources[key]
        resources[key] = limit
        reduced = capacity_plan(nodes.values(), [profile, single], 0, 0)
        assert reduced["gpu_profiles"][profile.id]["blocked_by"] == "no-fitting-node"
        assert not reduced["gpu_profiles"][single.id]["blocked_by"]
        resources[key] = nominal
    nodes["b"]["status"]["allocatable"][resource] = "1"
    rig.executor._validate_gpu_nodes(single)
    with pytest.raises(ClusterUnavailable, match="same node"):
        rig.executor._validate_gpu_nodes(profile)
    nodes["b"]["status"]["allocatable"][resource] = "3"
    assert capacity_plan(nodes.values(), [profile], 0, 0)["active_capacity"]["gpu"] == 2
    # The pair costs two GPU slots in the database, one Pod in the batch quota.
    values = {"workerQuota": {"priorityClasses": ["batch"], "hard": {"pods": "1", "limits.cpu": "6"}},
              "namespaceQuota": {"requests.nvidia.com/gpu": "2", "requests.memory": "24Gi"}}
    assert capacity_plan(nodes.values(), [profile], 0, 0, values=values)["active_capacity"]["gpu"] == 2
    for resource_name, hard in [("requests.nvidia.com/gpu", "1"), ("requests.memory", "23Gi")]:
        limited = {**values, "namespaceQuota": {resource_name: hard}}
        assert capacity_plan(nodes.values(), [profile], 0, 0, values=limited)["active_capacity"]["gpu"] == 0
    rig.executor._validate_gpu_nodes(profile)
    rig.executor._validate_gpu_nodes(profile, assigned_node="b")
    with pytest.raises(ClusterUnavailable, match="Assigned"):
        rig.executor._validate_gpu_nodes(profile, assigned_node="a")
    for kind in ("capacity", "allocatable"):
        for unexpected in ("nvidia.com/gpu.shared", "nvidia.com/mig-1g.5gb"):
            nodes["a"]["status"][kind][unexpected] = "1"
            with pytest.raises(ClusterUnavailable, match="shared"):
                rig.executor._validate_gpu_nodes(profile)
            rig.executor._validate_gpu_nodes(profile, assigned_node="b")
            del nodes["a"]["status"][kind][unexpected]
    nodes["b"]["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
    assert capacity_plan(nodes.values(), [profile], 0, 0)["active_capacity"]["gpu"] == 0
    with pytest.raises(ClusterUnavailable, match="Assigned"):
        rig.executor._validate_gpu_nodes(profile, assigned_node="b")
    del nodes["b"]["metadata"]["deletionTimestamp"]
    nodes["b"]["spec"] = {"unschedulable": True}
    with pytest.raises(ClusterUnavailable, match="same node"):
        rig.executor._validate_gpu_nodes(profile)
    rig.executor._validate_gpu_nodes(profile, assigned_node="b")


@pytest.mark.parametrize("checkpoint", ["octo-small", "octo-base"])
def test_simpler_mounts_selected_octo_only_in_the_policy_and_leases_two_devices(rig, checkpoint):
    from unittest.mock import patch
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.cluster_execution.artifact_store.simpler_inputs import LAYOUT

    doc = simpler_profile_document(rig, checkpoint)
    profile = ClusterProfile.from_dict(doc)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                         callback_url="https://api/internal/v1")
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "requirements": doc["resources"],
                "callback_url": "https://api/internal/v1", "image_digest": profile.image,
                "payload": {"schema": OBJECT_SCHEMA, "source_inputs": {"layout": LAYOUT}}}
    attempt = {"envelope": envelope, "attempt_id": "octo-pair", "job_name": "sim-octo", "request_sha256": "f" * 64}
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
    policy, simulator = pod["spec"]["containers"]
    for container in (policy, simulator):
        assert container["resources"]["limits"]["nvidia.com/gpu"] == "1"
        assert {"name": "SIM_PLATFORM_CONTAINER_GPU_COUNT", "value": "1"} in container["env"]
    assert any(m.get("subPath") == "model" and m["readOnly"] for m in policy["volumeMounts"])
    assert {m["subPath"] for m in simulator["volumeMounts"] if m["name"] == "execution-inputs"} == {"source/data", "source/assets"}
    with pytest.raises(ValueError, match="registered Octo checkpoint"):
        ClusterProfile.from_dict({**doc, "topology": {**doc["topology"], "checkpoint_id": "unknown"}})


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_robodojo_uses_one_policy_image_and_mounts_only_the_selected_checkpoint(rig, seed):
    from unittest.mock import patch
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
    from local_platform.robodojo.contracts import ASSET_REVISION

    checkpoint = f"robodojo-pi05-seed{seed}"
    layout = "robodojo-native/assets-stack-bowls-seed0"
    ref = {"ref": "artifact://default/00000000-0000-4000-8000-000000000001@1", "sha256": "c" * 64}
    peer = {"cpu_slots": 2, "memory_mib": 8192, "gpu_memory_mib": 4096, "ephemeral_storage_mib": 2048}
    topology = {"kind": "simulator-policy", "adapter": "pi05-robodojo", "checkpoint_id": checkpoint,
                "policy_image": "registry/robodojo-policy@sha256:" + "b" * 64, "policy_resources": peer}
    doc = cpu_profile(rig.profile)
    doc.update(id=checkpoint, topology=topology, model_artifact=ref, handlers=["service.native", "service.native_preflight"],
               source_artifact={**ref, "layout": layout, "file_count": 274, "expanded_bytes": 464945233},
               resources={"cpu_slots": 6, "memory_mib": 24576, "gpu_memory_mib": 16384, "ephemeral_storage_mib": 8192},
               gpu_class={"product": "fixture", "memory_mib": 24564})
    profile = ClusterProfile.from_dict(doc)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                         callback_url="https://api/internal/v1")
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "requirements": doc["resources"],
                "callback_url": "https://api/internal/v1", "image_digest": profile.image,
                "payload": {"schema": OBJECT_SCHEMA, "source_inputs": {"layout": layout}}}
    attempt = {"envelope": envelope, "attempt_id": "dojo-pair", "job_name": "sim-dojo", "request_sha256": "f" * 64}
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
    worker, policy = pod["spec"]["containers"]
    assert policy["image"] == topology["policy_image"]
    assert policy["command"][1:] == ["-m", "local_platform.cluster_execution.robodojo_peer"]
    for container in (worker, policy):
        assert container["resources"]["requests"]["nvidia.com/gpu"] == "1"
    paths = [m["mountPath"] for m in policy["volumeMounts"] if m.get("readOnly") and m.get("subPath") == "model"]
    assert any(path.endswith(f"/.models/{checkpoint}/{ASSET_REVISION}") for path in paths)
    assert not any(m.get("subPath", "").startswith("source/") for m in policy["volumeMounts"])
    assert not any("isaacsim/kit" in m["mountPath"] for m in worker["volumeMounts"])
    # Reuse the source claim for an independently locked sibling of the scene, never for the policy.
    cfg = rig.executor.configuration
    rig.executor.configuration = replace(cfg, model_input_claims={checkpoint: "weights"},
        evaluation_input_replicas={checkpoint: {"claim": "assets", "model": "2" * 64, "source": "3" * 64}})
    envelope["payload"].update(source_inputs=doc["source_artifact"], model_inputs=ref)
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
        worker, policy = pod["spec"]["containers"]
        mount, = [m for m in worker["volumeMounts"] if "isaacsim/kit" in m["mountPath"]]
        from local_platform.robodojo import camera_materials, kit
        from local_platform.robodojo.contracts import ROOT
        assert mount == {"name": "published-source", "readOnly": True, "subPath": kit.subpath(ROOT),
                         "mountPath": str(kit.extension_directory(cfg.runtime_root))}
        camera, = [m for m in worker["volumeMounts"] if m["mountPath"].endswith("/camera-materials")]
        assert camera == {"name": "published-source", "readOnly": True, "subPath": camera_materials.subpath(ROOT),
                          "mountPath": str(camera_materials.directory(cfg.runtime_root))}
        for other in [policy, *pod["spec"]["initContainers"]]:
            assert not any(m.get("subPath", "").startswith("robodojo-kit/") for m in other["volumeMounts"])
        camera["readOnly"] = False
        with pytest.raises(AttemptFenced, match="storage"):
            rig.executor._validate_pod_spec(attempt, pod)
        camera["readOnly"] = True
        mount["readOnly"] = False
        with pytest.raises(AttemptFenced, match="storage"):
            rig.executor._validate_pod_spec(attempt, pod)
    with pytest.raises(ValueError, match="fixed RoboDojo training checkpoint"):
        ClusterProfile.from_dict({**doc, "topology": {**topology, "checkpoint_id": "unknown"}})


def maniskill_profile_document(rig, adapter, binding):
    ref = {"ref": "artifact://default/00000000-0000-4000-8000-000000000001@1", "sha256": "c" * 64}
    peer = {"cpu_slots": 1, "memory_mib": 2048, "ephemeral_storage_mib": 1024, "gpu_memory_mib": 0}
    topology = {"kind": "simulator-policy", "adapter": adapter, "checkpoint_id": binding,
                "policy_image": "registry/ppo@sha256:" + "b" * 64, "policy_resources": peer}
    doc = cpu_profile(rig.profile)
    doc.update(topology=topology, handlers=["service.native", "service.native_preflight"], model_artifact=ref,
               resources={"cpu_slots": 5, "memory_mib": 14336, "ephemeral_storage_mib": 8192, "gpu_memory_mib": 6144},
               gpu_class={"product": "fixture", "memory_mib": 24564})
    return doc


@pytest.mark.parametrize(("adapter", "binding"), [
    ("maniskill-ppo", "maniskill-ppo.AnymalC-Reach-v1.pd_joint_delta_pos"), ("maniskill-rgb-sac", "rgb-sac"),
])
def test_maniskill_cpu_policy_mounts_only_checkpoints_and_sees_no_gpu(rig, adapter, binding):
    from unittest.mock import patch
    from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA

    doc = maniskill_profile_document(rig, adapter, binding)
    topology = doc["topology"]
    profile = ClusterProfile.from_dict(doc)
    rig.executor.configuration = replace(rig.config, profiles={profile.id: profile}, volumes=(), artifact_backend="s3",
                                         callback_url="https://api/internal/v1")
    envelope = {"profile_snapshot": profile.snapshot(), "profile_sha256": profile.sha256, "requirements": doc["resources"],
                "callback_url": "https://api/internal/v1", "image_digest": profile.image, "payload": {"schema": OBJECT_SCHEMA}}
    attempt = {"envelope": envelope, "attempt_id": "ppo-pair", "job_name": "sim-ppo", "request_sha256": "f" * 64}
    with patch.object(rig.store, "manifest", return_value=None):
        pod = rig.executor._manifest(attempt)["spec"]["template"]
        rig.executor._validate_pod_spec(attempt, pod)
    worker, policy = pod["spec"]["containers"]
    assert worker["resources"]["requests"]["nvidia.com/gpu"] == "1"
    assert "nvidia.com/gpu" not in policy["resources"]["limits"]
    assert {"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"} in policy["env"]
    assert [m["subPath"] for m in policy["volumeMounts"] if m["name"] == "execution-inputs" and m["readOnly"]] == ["model/checkpoints"]
    with pytest.raises(ValueError, match="registered ManiSkill"):
        ClusterProfile.from_dict({**doc, "topology": {**topology, "checkpoint_id": "unregistered"}})

def test_robotwin_transport_replays_only_the_frozen_scripts():
    from hashlib import sha256
    from local_platform.cluster_execution.models import AttemptFenced
    from local_platform.cluster_execution.paired_peer_source import peer_sources, transport_sha256

    expected = transport_sha256()
    scripts = peer_sources(expected)
    assert set(scripts) == {"robotwin_peer.py", "prewarm_policy.py"}
    assert peer_sources(expected, dict(scripts)) == scripts
    with pytest.raises(AttemptFenced):
        peer_sources(expected, {**scripts, "prewarm_policy.py": "changed"})

    original = {"robotwin_peer.py": "# older immutable transport"}
    previous = sha256(original["robotwin_peer.py"].encode()).hexdigest()
    assert peer_sources(previous, original) == original
    with pytest.raises(AttemptFenced):
        peer_sources(previous, scripts)
