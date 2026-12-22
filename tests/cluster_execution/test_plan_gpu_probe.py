"""Offline Job drafts and a two-party simulation. No GPU, Kubernetes client or service."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.executor import _resources
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.profile_v2 import container_resources
from local_platform.cluster_execution.protocol import AttemptProtocol
from local_platform.native import allocated_resources
from scripts.dev import audit_gpu_pair, check_gpu_pair as check, gpu_pair_records, plan_gpu_probe as probe
from tests.cluster_execution import test_gpu_pair_observations as records, test_gpu_pair_preflight as samples

candidate = samples.candidate
pair_run = samples.pair_run
trial = samples.trial


@pytest.fixture
def inputs(pair_run, trial):
    node, plugin, profile = pair_run[:3]
    node["apiVersion"] = "v1"
    return dict(node=node, plugin=plugin, profile=profile, trial_values=trial[1],
                priority_class=trial[2], pod_inventory=samples.inventory())


def pinned(root, inputs):
    result = dict(protect_namespace=["controller", "production"], reserve_vram_mib=4096)
    for name, doc in inputs.items():
        path = root / name
        data = json.dumps(doc).encode()
        path.write_bytes(data)
        result[name] = str(path), sha256(data).hexdigest()
    return result


@pytest.mark.parametrize("adapter", ["octo-simpler", "pi05-robotwin", "pi05-robocasa", "pi05-robodojo"])
def test_one_draft_one_node_both_shares_but_no_admission(tmp_path, pair_run, inputs, adapter):
    records.select_pair(pair_run, adapter)
    frozen = deepcopy(inputs)
    args = pinned(tmp_path, inputs)
    plan = probe.draft(**args)
    assert plan == probe.draft(**args) and frozen == inputs
    assert plan["status"] == "review-required"
    assert all(plan[k] is False for k in (
        "admission", "reuse_authorized", "approved", "qualified", "submitted",
        "deployed", "network_isolation_verified", "device_verified", "ownership_verified",
    ))
    job = plan["job"]
    assert job["kind"] == "Job" and job["metadata"]["namespace"] == "test-trial"
    assert "finalizers" not in job["metadata"]
    assert job["spec"]["completions"] == job["spec"]["parallelism"] == 1
    assert job["spec"]["backoffLimit"] == 0 and 0 < job["spec"]["activeDeadlineSeconds"] <= 180
    assert job["spec"]["podReplacementPolicy"] == "Failed"
    pod = job["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is pod["enableServiceLinks"] is False
    assert not {"nodeName", "initContainers", "ephemeralContainers", "serviceAccountName", "hostNetwork",
                "hostPID", "hostIPC", "imagePullSecrets", "resourceClaims"} & pod.keys()
    assert all(set(v) == {"name", "emptyDir"} and v["emptyDir"]["sizeLimit"] for v in pod["volumes"])
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["priorityClassName"] == "batch" and pod["preemptionPolicy"] == "Never"
    assert pod["nodeSelector"][check.MODE] == "paired-time-slicing"
    assert pod["nodeSelector"]["pool"] == "test"
    term, = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
    assert term == {"matchFields": [{"key": "metadata.name", "operator": "In", "values": ["workstation"]}]}
    profile = ClusterProfile.from_dict(inputs["profile"])
    assert plan["preflight"]["exclusive_profile_sha256"] == profile.sha256
    with pytest.raises(ValueError):
        profile.gpu_class.verified_device_count(inputs["node"])
    peer = "simulator" if adapter == "octo-simpler" else "policy"
    projection = gpu_pair_records.projected_devices(profile, pod, audit_gpu_pair._plans(profile))
    assert projection == dict(production_exclusive_slots=2, physical_cards_per_trial=1,
                              trial_shared_units={"worker": 1, peer: 1}, init_gpu_units=0)
    assert profile.sha256 == plan["preflight"]["exclusive_profile_sha256"]
    topology = profile.policy["topology"]
    first = container_resources(profile.resources.to_dict(), topology)
    assert [c["name"] for c in pod["containers"]] == ["worker", peer]
    for container, request, image in zip(pod["containers"], (first, topology[peer + "_resources"]),
                                         (profile.image, topology[peer + "_image"])):
        assert container["image"] == image and container["imagePullPolicy"] == "Never"
        assert container["command"] == ["/app/.venv/bin/python"]
        assert container["args"][:3] == ["-I", "-B", "-c"]
        assert "envFrom" not in container and "lifecycle" not in container
        names = {e["name"] for e in container["env"]}
        assert names == {"SIM_PLATFORM_POD_UID", "SIM_PLATFORM_CONTAINER_GPU_COUNT", "NVIDIA_DRIVER_CAPABILITIES"}
        assert container["securityContext"]["readOnlyRootFilesystem"] is True
        assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
        expected = _resources(request)
        for values in expected.values():
            values[check.SHARED] = values.pop(check.GPU)
        assert container["resources"] == expected
    assert not any(key in json.dumps(job) for key in ("SIM_PLATFORM_WORKER_TOKEN", "artifact://", "secretKeyRef",
                                                     "local_platform.cluster_pod", "callback_url", "worker_io"))
    assert pair_run[4]["gpu_uuid"] not in json.dumps(plan)


@pytest.mark.parametrize("fault", ["quota", "protected", "busy", "pending", "deleting", "cpu", "overhead", "pods"])
def test_no_draft_on_conflict_or_incomplete_evidence(tmp_path, inputs, fault):
    if fault == "quota":
        inputs["trial_values"]["namespaceQuota"]["pods"] = 2
    elif fault == "protected":
        values = inputs["trial_values"]
        values["workloadNamespace"] = values["clusterConfiguration"]["namespace"] = "production"
    elif fault == "cpu":
        inputs["pod_inventory"]["items"].append(samples.cpu_pod("resident"))
    elif fault == "overhead":
        inputs["profile"]["placement"]["runtimeClassName"] = "unmeasured"
    elif fault == "pods":
        del inputs["node"]["status"]["allocatable"]["pods"]
    else:
        other = samples.pod("other")
        if fault == "pending":
            other["spec"].pop("nodeName")
            other["status"]["phase"] = "Pending"
        if fault == "deleting":
            other["metadata"]["deletionTimestamp"] = "2026-10-01T01:02:03Z"
        inputs["pod_inventory"]["items"].append(other)
    result = probe.draft(**pinned(tmp_path, inputs))
    assert result["job"] is None and not result["admission"]
    assert result["status"] in {"blocked", "insufficient-evidence"}


def test_other_pool_and_other_node_cannot_take_this_node(tmp_path, inputs):
    other = samples.pod("other", host="elsewhere")
    other["spec"]["containers"][0]["env"] = [{"name": "PRIVATE", "value": "redacted-fixture"}]
    waiting = samples.pod("waiting", host="", phase="Pending")
    waiting["spec"].update(nodeSelector={check.MODE: "exclusive"},
                           containers=[{"name": "one", "resources": {"limits": {check.GPU: 1}}}])
    inputs["pod_inventory"] = samples.inventory(other, waiting)
    result = probe.draft(**pinned(tmp_path, inputs))
    assert result["job"] and not result["admission"]
    assert "redacted-fixture" not in json.dumps(result)


@pytest.mark.parametrize("namespace", ["default", "kube-system"])
def test_site_must_provide_a_separate_trial_namespace(tmp_path, inputs, namespace):
    values = inputs["trial_values"]
    values["workloadNamespace"] = values["clusterConfiguration"]["namespace"] = namespace
    with pytest.raises(ValueError, match="dedicated"):
        probe.draft(**pinned(tmp_path, inputs))


def test_draft_does_not_inherit_business_command_or_service_account(tmp_path, inputs):
    inputs["profile"].update(service_account="business-worker",
                             command=["/other/python", "-m", "local_platform.cluster_pod"])
    job = probe.draft(**pinned(tmp_path, inputs))["job"]
    assert "business-worker" not in json.dumps(job) and "/other/python" not in json.dumps(job)
    args = pinned(tmp_path, inputs)
    inputs["pod_inventory"]["metadata"]["resourceVersion"] = "new-snapshot"
    newer = probe.draft(**pinned(tmp_path, inputs))["job"]
    assert job["metadata"]["name"] != newer["metadata"]["name"]
    with pytest.raises(ValueError, match="changed"):
        probe.draft(**args)


def _offline(command, *args):
    return subprocess.run([sys.executable, "-BES", "-m", "scripts.dev." + command, *args],
                          cwd=Path(__file__).resolve().parents[2], check=True, text=True,
                          capture_output=True, timeout=30).stdout


@pytest.mark.parametrize("command", ["audit_gpu_probe", "project_gpu_pair", "audit_gpu_pair", "audit_gpu_handoff"])
def test_observation_tools_start_without_site_packages(command):
    assert "usage:" in _offline(command, "--help")


def test_pins_and_required_snapshots_fail_closed(tmp_path, inputs, capsys):
    args = pinned(tmp_path, inputs)
    cli = ["--protect-namespace", "production", "--reserve-vram-mib", "4096"]
    for key in inputs:
        cli.extend(["--" + key.replace("_", "-"), *args[key]])
    assert probe.main(cli) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["job"]["kind"] == "Job"
    assert json.loads(_offline("plan_gpu_probe", *cli)) == plan
    (tmp_path / "pod_inventory").write_bytes(b"{}")
    with pytest.raises(SystemExit):
        probe.main(cli)
    assert not capsys.readouterr().out
    inputs["pod_inventory"]["metadata"]["continue"] = "missing-page"
    with pytest.raises(ValueError, match="complete"):
        probe.draft(**pinned(tmp_path, inputs))
    inputs["pod_inventory"] = samples.inventory()
    with pytest.raises(ValueError, match="reserve"):
        probe.draft(**{**pinned(tmp_path, inputs), "reserve_vram_mib": 4097})
    inputs["profile"]["topology"] = "single-worker"
    with pytest.raises(ValueError):
        probe.draft(**pinned(tmp_path, inputs))


class Driver:
    """Only the CUDA API calls in the rendered script. Never load a host library."""

    def __init__(self, card, *, corrupt=False, count=1):
        self.card = UUID(card.removeprefix("GPU-"))
        self.corrupt, self.count = corrupt, count
        self.held = self.allocated = False
        self.events = []

    def cuInit(self, flags):
        return 0

    def cuDeviceGetCount(self, out):
        out._obj.value = self.count
        return 0

    def cuDeviceGet(self, out, ordinal):
        assert ordinal == 0
        out._obj.value = 7
        return 0

    def cuDeviceGetUuid_v2(self, out, device):
        assert device.value == 7
        out._obj[:] = self.card.bytes
        return 0

    def cuCtxCreate_v2(self, out, flags, device):
        assert device.value == 7 and not self.held
        out._obj.value = 100
        self.held = True
        return 0

    def cuCtxDestroy_v2(self, ctx):
        assert ctx.value == 100 and self.held and not self.allocated
        self.held = False
        self.events.append("destroyed")
        return 0

    def cuMemAlloc_v2(self, out, size):
        assert self.held and not self.allocated and size.value == 1
        out._obj.value = 101
        self.allocated = True
        return 0

    def cuMemsetD8_v2(self, address, value, size):
        assert self.allocated and address.value == 101 and size.value == 1
        self.byte = value.value
        self.events.append("stored")
        return 0

    def cuMemcpyDtoH_v2(self, out, address, size):
        assert self.allocated and address.value == 101 and size.value == 1
        out._obj.value = 0 if self.corrupt else self.byte
        self.events.append("read")
        return 0

    def cuMemFree_v2(self, address):
        assert self.held and self.allocated and address.value == 101
        self.allocated = False
        self.events.append("freed")
        return 0


def loaded(container):
    # Execute the exact pinned body in a module namespace, excluding its real __main__ entry.
    module = {"__name__": "simulated_probe"}
    exec(container["args"][3], module)
    return module, json.loads(container["args"][4])


def measurement(card):
    def bootstrap(requirements, output):
        assert output == "/tmp" and requirements["gpu_memory_mib"] > 0
        return dict(schema="sim-platform-bootstrap.v1", cuda_visible_uuids=[card],
                    gpu_devices=[dict(uuid=card, memory_total_mib=24576, memory_free_mib=20241)])
    return bootstrap


def test_actual_worker_bootstrap_uses_container_ordinal_not_the_host_index(tmp_path, inputs, pair_run, monkeypatch):
    from local_platform.cluster_execution import worker
    from local_platform.execution_capacity import gpu
    from local_platform.native import cpu_resources

    job = probe.draft(**pinned(tmp_path, inputs))["job"]
    container = job["spec"]["template"]["spec"]["containers"][0]
    module, args = loaded(container)
    card = pair_run[4]["gpu_uuid"]
    driver = Driver(card)
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "7")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(ctypes, "CDLL", lambda name: driver)
    monkeypatch.setattr(worker, "_memory_limits", lambda: [16384 * worker.MIB])
    monkeypatch.setattr(cpu_resources, "quota_limits", lambda: [4])
    monkeypatch.setattr(cpu_resources, "available_slots", lambda: 4)
    stat = SimpleNamespace(f_bavail=8192, f_frsize=worker.MIB)
    monkeypatch.setattr(worker, "os", SimpleNamespace(statvfs=lambda path: stat))

    def report(command, **kwargs):
        if command[0] == "nvidia-smi":
            return SimpleNamespace(stdout=f"7,{card},test,24576,20100,None")
        assert command[1:] == ["-c", gpu._CUDA_VISIBLE_UUIDS]
        return SimpleNamespace(returncode=0, stdout=json.dumps([card]))

    monkeypatch.setattr(gpu, "subprocess", SimpleNamespace(run=report))
    module["time"] = SimpleNamespace(sleep=lambda _: None, monotonic=iter([0, 47, 95]).__next__)
    for stage in ("held", "checked"):
        peer = dict(role=args[1], profile=args[-1], pod_uid="same-pod", uuid=card, stage=stage)
        (tmp_path / ("simulator." + stage)).write_text(json.dumps(peer))
    result = module["run"](*args, "same-pod", tmp_path, driver, worker.bootstrap, allocated_resources._verify_cuda)
    assert result["bootstrap"]["cuda_visible_uuids"] == [card]
    assert len(json.dumps(result).encode()) < 4096
    # The probe never asserts an authenticated business-image identity.
    with pytest.raises(AttemptFenced, match="image identity"):
        AttemptProtocol._validate_container(args[2], container["image"], result["bootstrap"])


def test_two_contexts_must_coexist_and_release(tmp_path, inputs, pair_run, monkeypatch):
    import time
    job = probe.draft(**pinned(tmp_path, inputs))["job"]
    containers = job["spec"]["template"]["spec"]["containers"]
    card = pair_run[4]["gpu_uuid"]
    drivers = [Driver(card), Driver(card)]
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(ctypes, "CDLL", lambda name: Driver(card))

    def pause(seconds):
        if seconds == 10:
            assert all(d.held and d.allocated for d in drivers)
        else:
            time.sleep(.001)

    def run(container, driver):
        module, args = loaded(container)
        module["time"] = SimpleNamespace(sleep=pause, monotonic=time.monotonic)
        return module["run"](*args, "same-pod", tmp_path, driver, measurement(card), allocated_resources._verify_cuda)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, containers, drivers))
    assert [r["role"] for r in results] == ["worker", "simulator"]
    assert all(r["byte_roundtrip"] and not r["admission"] and not r["qualified"] for r in results)
    assert all(r["bootstrap"]["gpu_devices"][0]["uuid"] == card for r in results)
    assert all(d.events == ["stored", "read", "freed", "destroyed"] for d in drivers)


@pytest.mark.parametrize("fault", ["ordinal", "multiple", "missing", "peer-card", "peer-pod", "readback", "cancel"])
def test_no_success_record_on_mismatch_or_interruption(tmp_path, inputs, pair_run, monkeypatch, fault):
    job = probe.draft(**pinned(tmp_path, inputs))["job"]
    module, args = loaded(job["spec"]["template"]["spec"]["containers"][0])
    card = pair_run[4]["gpu_uuid"]
    other = "GPU-22222222-3333-4444-5555-666666666666"
    driver = Driver(other if fault == "ordinal" else card, count=2 if fault == "multiple" else 1,
                    corrupt=fault == "readback")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(ctypes, "CDLL", lambda name: driver)
    if fault != "missing":
        marker = dict(pod_uid="wrong" if fault == "peer-pod" else "same-pod", profile=args[-1], role="simulator",
                      uuid=other if fault == "peer-card" else card, stage="held")
        (tmp_path / "simulator.held").write_text(json.dumps(marker))

    def pause(seconds):
        assert seconds == 10
        if fault == "cancel":
            module["terminate"](15, None)

    module["time"] = SimpleNamespace(sleep=pause, monotonic=iter([0, 47, 95]).__next__)
    with pytest.raises(SystemExit if fault == "cancel" else RuntimeError) as failure:
        module["run"](*args, "same-pod", tmp_path, driver, measurement(card), allocated_resources._verify_cuda)
    if fault == "cancel":
        assert failure.value.code == 143
    if fault in {"multiple", "ordinal"}:
        assert driver.events == []
    else:
        assert driver.events[-2:] == ["freed", "destroyed"]
    assert not driver.held and not driver.allocated and not (tmp_path / "worker.checked").exists()


def runtime_inputs(inputs):
    inputs["profile"]["placement"].update(runtimeClassName="nvidia", tolerations=[
        {"key": "workload", "effect": "NoSchedule", "operator": "Equal", "value": "gpu"}])
    inputs["runtime_class"] = dict(apiVersion="node.k8s.io/v1", kind="RuntimeClass", handler="nvidia",
                                   metadata=dict(name="nvidia", uid="trial-runtime", resourceVersion="3"))


def test_pinned_runtime_and_tolerations_survive_projection(tmp_path, inputs):
    runtime_inputs(inputs)
    args = pinned(tmp_path, inputs)
    report = probe.draft(**args)
    assert report["status"] == "review-required" and not report["admission"]
    spec = report["job"]["spec"]["template"]["spec"]
    assert spec["runtimeClassName"] == "nvidia"
    assert spec["tolerations"] == inputs["profile"]["placement"]["tolerations"]
    assert report["input_sha256"]["runtime_class"] == args["runtime_class"][1]
    inputs["runtime_class"]["metadata"]["uid"] = "replaced"
    assert probe.draft(**pinned(tmp_path, inputs))["job"]["metadata"]["name"] != report["job"]["metadata"]["name"]
    with pytest.raises(ValueError, match="changed"):
        probe.draft(**args)


@pytest.mark.parametrize("fault", ["name", "uid", "version", "deletion", "wrong-kind", "handler", "overhead",
                                   "scheduling", "unrequested"])
def test_runtime_class_evidence_must_not_change_projected_placement(tmp_path, inputs, fault):
    runtime_inputs(inputs)
    runtime = inputs["runtime_class"]
    if fault == "unrequested":
        del inputs["profile"]["placement"]["runtimeClassName"]
    elif fault in {"name", "uid", "version", "deletion"}:
        runtime["metadata"].update({"name": {"name": "other"}, "uid": {"uid": ""},
                                    "version": {"resourceVersion": ""},
                                    "deletion": {"deletionTimestamp": "now"}}[fault])
    else:
        runtime.update({"wrong-kind": {"kind": "Node"}, "handler": {"handler": ""},
                        "overhead": {"overhead": {"podFixed": {"cpu": "1"}}},
                        "scheduling": {"scheduling": {"nodeSelector": {"zone": "other"}}}}[fault])
    with pytest.raises(ValueError, match="RuntimeClass"):
        probe.draft(**pinned(tmp_path, inputs))
