from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock, call
import json
import os
import sys

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile, GPUClass
from local_platform.execution_capacity.resources import Resources
from scripts.dev import check_workstation_disk as disk
from scripts.dev.configure_cluster_pools import capacity_plan


@pytest.fixture
def mounted_volume(tmp_path, monkeypatch):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
    finally:
        os.close(fd)
    dev = tmp_path.stat().st_dev
    entry = {
        "id": int(info.split("mnt_id:")[1].split()[0]),
        "target": str(tmp_path),
        "source": "/dev/test-volume",
        "uuid": str(uuid4()),
        "fsroot": "/",
        "fstype": "ext4",
        "maj:min": f"{os.major(dev)}:{os.minor(dev)}",
        "options": "rw,nodev",
    }

    def find_mount(args, **kwargs):
        assert args[:5] == ["findmnt", "--kernel", "--json", "--mountpoint", entry["target"]]
        columns = args[args.index("--output") + 1].lower().split(",")
        return SimpleNamespace(stdout=json.dumps({"filesystems": [{key: entry[key] for key in columns}]}))

    monkeypatch.setattr(disk.subprocess, "run", find_mount)
    return entry


def test_low_space_can_be_measured_but_cannot_pass_admission(tmp_path, mounted_volume, monkeypatch):
    usage = SimpleNamespace(f_bavail=4, f_frsize=1024, f_blocks=20)
    monkeypatch.setattr(disk.os, "fstatvfs", lambda fd: usage)
    uuid = mounted_volume["uuid"]
    measurement = disk.inspect_mount(tmp_path, uuid, 4097, 8192)
    assert measurement["available_bytes"] == 4096 and measurement["below_warning"]
    with pytest.raises(ValueError, match="below its stop watermark"):
        disk.check_mount(tmp_path, uuid, 4097, 8192)
    assert disk.check_mount(tmp_path, uuid, 4096, 8192) == measurement
    with pytest.raises(ValueError, match="watermarks"):
        disk.inspect_mount(tmp_path, uuid, 8192, 4097)
    with pytest.raises(ValueError, match="identity"):
        disk.inspect_mount(tmp_path, uuid4(), 4097, 8192)
    mounted_volume["options"] = "ro,nodev"
    with pytest.raises(ValueError, match="write mode"):
        disk.inspect_mount(tmp_path, uuid, 4097, 8192)


def test_mount_checks_real_open_directory_identity_watermark_and_symlinks(tmp_path, mounted_volume):
    entry = mounted_volume
    uuid = entry["uuid"]
    directory = tmp_path / "data" / "objects"
    directory.mkdir(parents=True)
    observation = disk.check_mount(tmp_path, uuid, 1, 2**61, [directory.parent, directory])
    assert observation["below_warning"] and observation["available_bytes"] > 0
    with pytest.raises(ValueError, match="enrolled volume"):
        disk.check_mount(tmp_path, uuid, 1, 2, [tmp_path.parent])
    with pytest.raises(ValueError, match="watermark"):
        disk.check_mount(tmp_path, uuid, 2**61, 2**62)
    with pytest.raises(ValueError, match="identity"):
        disk.check_mount(tmp_path, uuid4(), 1, 2)
    entry["options"] = "ro"
    with pytest.raises(ValueError, match="write mode"):
        disk.check_mount(tmp_path, uuid, 1, 2)
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        disk.check_mount(linked, uuid, 1, 2)


@pytest.mark.parametrize("changed", ["root", "data", "missing-id"])
def test_same_device_mount_replacement_cannot_report_healthy(tmp_path, mounted_volume, monkeypatch, capsys, changed):
    directory = tmp_path / "data" / "objects"
    directory.mkdir(parents=True)
    # A bind can redirect objects to another mount without changing st_dev.
    changed_path = tmp_path if changed == "root" else directory
    changed_id = mounted_volume["id"] + 1
    read_text = Path.read_text

    def fd_info(path, *args, **kwargs):
        if path.parent == Path("/proc/self/fdinfo") and os.path.samestat(os.fstat(int(path.name)), changed_path.stat()):
            return "pos:\t0\n" if changed == "missing-id" else f"mnt_id:\t{changed_id}\n"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fd_info)
    monkeypatch.setattr(sys, "argv", [
        "check", "--mount", str(tmp_path), "--uuid", mounted_volume["uuid"], "--directory", str(directory),
        "--stop-bytes", "1", "--warn-bytes", "2", "--report-to", "/monitor",
    ])
    report = Mock()
    monkeypatch.setattr(disk, "report_observation", report)
    assert disk.main() == 1
    report.assert_called_once_with(Path("/monitor"), None)
    console = capsys.readouterr()
    assert not console.out and "Storage preflight failed" in console.err

    if changed == "data":
        # A volume mounted at its filesystem root can be checked independently in its own namespace.
        mounted_volume.update(target=str(directory), id=str(changed_id))
        result = disk.check_mount(directory, mounted_volume["uuid"], 1, 2, [directory])
        assert result["mount"] == str(directory)


def pool_node(name, devices=3):
    labels = {
        "nvidia.com/gpu.product": "Test-GPU",
        "execution.sim-platform.io/gpu-sharing": "exclusive",
        "nvidia.com/gpu.count": str(devices),
        "nvidia.com/gpu.memory": "8192",
    }
    return {
        "metadata": {"uid": name, "name": name, "labels": labels},
        "spec": {},
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "capacity": {"nvidia.com/gpu": str(devices)},
            "allocatable": {
                "cpu": "14500m",
                "pods": "110",
                "memory": "40Gi",
                "ephemeral-storage": "24Gi",
                "nvidia.com/gpu": str(devices),
            },
        },
    }


def test_lane_capacity_counts_each_ready_node_with_resources_for_cpu_and_gpu():
    cpu = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(2, 1024, 0, 1024))
    spec = GPUClass(
        "render",
        "Test-GPU",
        8192,
        {"nvidia.com/gpu.product": "Test-GPU", "execution.sim-platform.io/gpu-sharing": "exclusive"},
    )
    gpu = replace(cpu, id="render", handlers=("gpu.probe",), resources=Resources(2, 2048, 4096, 2048), gpu_class=spec)
    first, second, cordoned, tainted, low_disk = [
        pool_node(n) for n in ("first", "second", "cordoned", "tainted", "low-disk")
    ]
    second["status"]["allocatable"]["nvidia.com/gpu"] = "1"
    cordoned["spec"]["unschedulable"] = True
    tainted["spec"]["taints"] = [{"key": "dedicated", "value": "other", "effect": "NoSchedule"}]
    low_disk["status"]["allocatable"]["ephemeral-storage"] = "3Gi"
    plan = capacity_plan([first, second, cordoned, tainted, low_disk], [cpu, gpu], 2, 3072, 2048)
    assert [(n["node"], n["cpu_jobs"], n["gpu_jobs"]) for n in plan["nodes"]] == [
        ("first", 3, 3),
        ("second", 5, 1),
        ("low-disk", 1, 0),
    ]
    assert plan["active_capacity"] == {"cpu": 9, "gpu": 4}
    assert plan["gpu_node_slots"] == {"first": 3, "second": 1}
    for bad in (
        {"nvidia.com/gpu.sharing-strategy": "time-slicing"},
        {"nvidia.com/gpu.memory": "2048"},
        {"nvidia.com/gpu.count": "8"},
    ):
        invalid = deepcopy(first)
        invalid["metadata"]["labels"].update(bad)
        with pytest.raises(ValueError, match="GPU class"):
            capacity_plan([invalid], [cpu, gpu], 2, 3072, 2048)


def test_node_pod_capacity_bounds_the_combined_lanes_independently_of_quota():
    cpu = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(2, 1024, 0, 1024))
    spec = GPUClass("render", "Test-GPU", 8192, {"nvidia.com/gpu.product": "Test-GPU",
                                                   "execution.sim-platform.io/gpu-sharing": "exclusive"})
    gpu = replace(cpu, id="gpu", resources=Resources(2, 2048, 4096, 2048), gpu_class=spec)
    nodes = [pool_node("small"), pool_node("large")]
    nodes[0]["status"]["allocatable"]["pods"] = "2"
    nodes[1]["status"]["allocatable"]["pods"] = "4000m"

    def size(reserve, **limits):
        return capacity_plan(nodes, [cpu, gpu], 0, 0, reserve_pods=reserve, **limits)

    plan = size(1)
    assert plan["reserve_per_node"]["pods"] == 1
    assert plan["active_capacity"] == {"cpu": 2, "gpu": 2}
    assert plan["gpu_profiles"]["gpu"]["fitting_nodes"] == ["large"]
    assert plan["nodes"][0]["allocatable"]["pods"] == "2"
    assert size(1, max_cpu_jobs=0)["active_capacity"] == {"cpu": 0, "gpu": 4}
    assert size(1, max_gpu_slots=0)["active_capacity"] == {"cpu": 4, "gpu": 0}
    assert size(1, values={"namespaceQuota": {"pods": "2"}})["active_capacity"] == {"cpu": 1, "gpu": 1}
    assert size(4)["active_capacity"] == {"cpu": 0, "gpu": 0}
    assert size(5)["gpu_profiles"]["gpu"]["blocked_by"] == "no-fitting-node"
    for reserve in (-1, True, 1.5):
        with pytest.raises(ValueError, match="reserves"):
            size(reserve)
    # A CPU profile that cannot run here consumes neither the node budget nor the namespace allowance.
    large = replace(cpu, resources=Resources(16, 1024, 0, 1024))
    plan = capacity_plan(nodes, [large, gpu], 0, 0, reserve_pods=1, values={"namespaceQuota": {"pods": "4"}})
    assert plan["active_capacity"] == {"cpu": 0, "gpu": 4}


def test_quotas_bound_the_combined_lanes_once_across_nodes():
    cpu = ClusterProfile("data", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(2, 2048, 0, 1024))
    spec = GPUClass("render", "Test-GPU", 8192, {"nvidia.com/gpu.product": "Test-GPU",
                                                   "execution.sim-platform.io/gpu-sharing": "exclusive"})
    gpu = replace(cpu, id="inference", resources=Resources(4, 4096, 4096, 2048), gpu_class=spec)
    nodes = [pool_node("one"), pool_node("two")]

    def size(**limits):
        return capacity_plan(nodes, [cpu, gpu], 0, 0, values={"namespaceQuota": {
            "requests.cpu": "10500m", "limits.cpu": "8", "limits.memory": "9Gi", "pods": "4",
            "requests.nvidia.com/gpu": "2", "requests.nvidia.com/gpu.shared": "0"
        }}, **limits)["active_capacity"]

    assert size() == {"cpu": 2, "gpu": 1}
    assert size(max_cpu_jobs=0) == {"cpu": 0, "gpu": 2}
    assert size(max_gpu_slots=0) == {"cpu": 4, "gpu": 0}
    assert size(max_cpu_jobs=1, max_gpu_slots=0) == {"cpu": 1, "gpu": 0}
    assert size(max_cpu_jobs=0, max_gpu_slots=0) == {"cpu": 0, "gpu": 0}
    zero = {"namespaceQuota": {"requests.nvidia.com/gpu": 0, "limits.ephemeral-storage": "1536Mi"}}
    assert capacity_plan(nodes, [cpu, gpu], 0, 0, values=zero)["active_capacity"] == {"cpu": 1, "gpu": 0}
    with pytest.raises(ValueError, match="Duplicate node"):
        capacity_plan([nodes[0], nodes[0]], [cpu], 0, 0)
    for invalid in (True, -1, 2.5):
        with pytest.raises(ValueError, match="Dispatch limits"):
            size(max_cpu_jobs=invalid)


@pytest.mark.parametrize("values", [
    {"namespaceQuota": {"hard": {"requests.nvidia.com/gpu": "0"}}},
    {"namespaceQuota": {"requests.nvidia.com/gpu": "0.5"}},
    {"namespaceQuota": {"requests.cpu": "unlimited"}},
    {"namespaceQuota": {"limits.nvidia.com/gpu": 0}},
    {"workerQuota": {"hard": {"pods": "1"}}},
    {"workerQuota": {"priorityClasses": ["another-pool"], "hard": {"pods": "1"}}},
])
def test_invalid_or_unmatched_quota_is_not_ignored(values):
    profile = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(1, 512, 0, 1024))
    with pytest.raises(ValueError):
        capacity_plan([pool_node("only")], [profile], 0, 0, values=values)


@pytest.mark.parametrize("quota,expected", [
    ({"requests.storage": "2Gi"}, 1),
    ({"requests.storage": "2254Mi"}, 2),
    ({"fast.storageclass.storage.k8s.io/requests.storage": "1Gi"}, 0),
    ({"slow.storageclass.storage.k8s.io/persistentvolumeclaims": "0"}, 7),
    ({"persistentvolumeclaims": "3"}, 3),
])
def test_worker_ephemeral_claim_uses_the_job_request_including_headroom(quota, expected):
    profile = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(2, 512, 0, 1024))
    site = {"clusterConfiguration": {"input_storage_classes": {"cpu": "fast"}}, "namespaceQuota": quota}
    assert capacity_plan([pool_node("only")], [profile], 0, 0, values=site)["active_capacity"]["cpu"] == expected


def site_configuration(*profiles):
    return {"schema": "sim-platform-cluster.v1", "namespace": "tests", "artifact_backend": "s3",
            "callback_url": "https://controller.tests.svc/internal/v1", "volumes": [],
            "profiles": [profile.snapshot() for profile in profiles]}


def test_offline_preview_cannot_change_dispatch_capacity(tmp_path, monkeypatch, capsys):
    from scripts.dev import configure_cluster_pools as tool

    node_list, config = tmp_path / "nodes.json", tmp_path / "values.json"
    node_list.write_text(json.dumps({"items": [pool_node("one"), pool_node("two")]}))
    profile = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(2, 1024, 0, 1024))
    config.write_text(json.dumps({"clusterConfiguration": {"profiles": [profile.snapshot()]},
                                  "namespaceQuota": {"pods": "3"}}))
    monkeypatch.setattr(tool.subprocess, "check_output", lambda *a: pytest.fail("unexpected kubectl call"))
    monkeypatch.setattr(tool, "connect", lambda *a: pytest.fail("unexpected database connection"))
    base = ["sizing", "--node-inventory", str(node_list), "--config", str(config),
            "--reserve-cpu", "2", "--reserve-memory-mib", "2048", "--max-gpu-slots", "0"]
    for limit in (None, 1):
        monkeypatch.setattr(sys, "argv", base if limit is None else [*base, "--max-cpu-jobs", str(limit)])
        tool.main()
        report = json.loads(capsys.readouterr().out)
        assert report["active_capacity"] == {"cpu": limit or 3, "gpu": 0}
        assert report["inventory_source"] == "offline"
        assert report["configuration_check"] == "profiles-only"
    config.write_text(json.dumps({"profiles": [profile.snapshot()]}))
    monkeypatch.setattr(sys, "argv", base)
    tool.main()
    unbounded = json.loads(capsys.readouterr().out)
    assert unbounded["configuration_check"] == "profiles-only"
    assert unbounded["active_capacity"]["cpu"] > 3 and unbounded["quotas"] == []
    for flag in ("--apply-to", "--node-selector"):
        monkeypatch.setattr(sys, "argv", [*base, flag, "unused"])
        with pytest.raises(SystemExit, match="2"):
            tool.main()


@pytest.mark.parametrize("inventory", ["offline", "live", "apply"])
def test_pool_checks_site_before_live_query_or_write(tmp_path, monkeypatch, capsys, inventory):
    from scripts.dev import configure_cluster_pools as tool

    monkeypatch.setattr(tool.subprocess, "check_output", lambda *a: pytest.fail("unexpected kubectl call"))
    monkeypatch.setattr(tool, "connect", lambda *a: pytest.fail("unexpected database connection"))
    config, nodes = tmp_path / "config.json", tmp_path / "nodes.json"
    nodes.write_text(json.dumps({"items": [pool_node("one")]}))
    args = ["sizing", "--config", str(config), "--reserve-cpu", "1", "--reserve-memory-mib", "512"]
    args.extend(["--node-inventory", str(nodes)] if inventory == "offline"
                else ["--kubeconfig", "unused", "--node-selector", "pool=test"])
    if inventory == "apply":
        args.extend(["--apply-to", "unused"])
    monkeypatch.setattr(sys, "argv", args)
    profile = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(1, 512, 0, 1024))
    site = site_configuration(profile)
    slim = {"profiles": site["profiles"]}
    invalid = [
        {k: v for k, v in site.items() if k != "volumes"},
        {"clusterConfiguration": {**site, "routes": {"probe": "missing"}}},
        {"clusterConfiguration": slim, "workloadNamespace": "tests"},
    ]
    if inventory != "offline":
        invalid.extend([slim, {"clusterConfiguration": slim, "namespaceQuota": {"pods": 1}}])
    for document in invalid:
        config.write_text(json.dumps(document))
        with pytest.raises(SystemExit, match="2"):
            tool.main()
        assert "configuration" in capsys.readouterr().err


def test_sizing_records_gpu_profiles_and_rejects_incomplete_live_snapshots(tmp_path, monkeypatch, capsys):
    from scripts.dev import configure_cluster_pools as tool

    spec = GPUClass("render", "Test-GPU", 8192, {"nvidia.com/gpu.product": "Test-GPU",
                                                   "execution.sim-platform.io/gpu-sharing": "exclusive"})
    first = ClusterProfile("small", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(1, 512, 4096, 1024),
                           gpu_class=spec)
    large = replace(first, id="large", resources=Resources(10, 65536, 4096, 2048))
    with pytest.raises(ValueError, match="Duplicate profile"):
        capacity_plan([], [first, first], 0, 0)
    config = tmp_path / "gpu-values.json"
    config.write_text(json.dumps(site_configuration(first, large)))
    args = ["sizing", "--kubeconfig", "test-only", "--node-selector", "gpu=test", "--config", str(config),
            "--reserve-cpu", "1", "--reserve-memory-mib", "1024", "--apply-to", "no-such-credential"]
    monkeypatch.setattr(sys, "argv", args)
    db = Mock(transaction=nullcontext)
    monkeypatch.setattr(tool, "require_schema", Mock())
    old = ["f" * 64]
    db.execute.return_value.fetchall.return_value = [
        ("cpu", 1, None, False, None, None, None, None), ("gpu", 1, old, True, 1, 0, None, None),
    ]
    monkeypatch.setattr(tool, "connect", lambda _: nullcontext(db))
    inventory = {"kind": "NodeList", "items": [pool_node("one", 1)]}
    kube = Mock()
    monkeypatch.setattr(tool.subprocess, "check_output", kube)
    for incomplete in ({"continue": "next"}, {"remainingItemCount": 1}):
        kube.return_value = json.dumps({**inventory, "metadata": incomplete})
        with pytest.raises(SystemExit):
            tool.main()
        db.execute.assert_not_called()
    allocatable = inventory["items"][0]["status"]["allocatable"]
    del allocatable["pods"]
    kube.return_value = json.dumps(inventory)
    with pytest.raises(ValueError, match="allocatable.pods"):
        tool.main()
    allocatable["pods"] = "1500m"
    kube.return_value = json.dumps(inventory)
    with pytest.raises(ValueError, match="whole node Pod"):
        tool.main()
    db.execute.assert_not_called()
    allocatable["pods"] = "2"
    monkeypatch.setattr(sys, "argv", [*args, "--reserve-pods", "1"])
    kube.return_value = json.dumps(inventory)
    tool.main()
    result = json.loads(capsys.readouterr().out)
    assert result["gpu_profiles"]["small"]["fitting_nodes"] == ["one"]
    assert result["gpu_profiles"]["large"]["blocked_by"] == "no-fitting-node"
    assert result["previous_gpu_profile_digests"] == old
    assert result["reserve_per_node"]["pods"] == 1
    assert result["previous_serial_gpu"] and not result["serial_gpu"]
    assert result["previous_gpu_mode_capacity"] == {"exclusive": 1, "paired-time-slicing": 0}
    assert result["previous_gpu_node_bindings"] is None
    assert set(result["gpu_node_bindings"][first.sha256]) == {"one"}
    assert result["previous_gpu_node_slots"] is None and result["gpu_node_slots"] == {"one": 1}
    assert db.execute.call_args.args[1] == (1, [first.sha256], False, 1, 0, json.dumps(result["gpu_node_bindings"]),
                                             json.dumps({"one": 1}), "gpu")


@pytest.mark.parametrize("allowed,capacity,active,expected", [
    ([], 3, 0, "GPU_PROFILE_NOT_SIZED"),
    (["other"], 2, 1, "GPU_PROFILE_NOT_SIZED"),
    (["frozen"], 1, 0, "POOL_CAPACITY_INSUFFICIENT"),
    (["frozen"], 2, 1, "ACTIVE_POOL_FULL"),
    (["frozen"], 3, 1, None),
    (None, 2, 0, None),
])
def test_profile_and_active_capacity_get_rechecked_under_the_pool_lock(allowed, capacity, active, expected):
    from local_platform.cluster_execution.ledger.postgres_attempts import LedgerRow
    from local_platform.cluster_execution.ledger.scheduling import SchedulingRepository, ActivePoolFull

    spec = json.dumps({"profile_snapshot": {"gpu_class": {"sharing": "exclusive"}}})
    request = {"pool_id": "gpu", "spec": spec, "profile_digest": "frozen"}
    pool = {"demand": 2, "active_capacity": capacity, "gpu_profile_digests": allowed, "storage_ok": True, "calibrated": False,
            "exclusive_gpu_capacity": None, "paired_gpu_capacity": None}
    db = Mock()
    scheduler = SchedulingRepository(db)

    def execute(sql, params):
        cursor = Mock()
        if "execution_pools" in sql:
            assert params == ("frozen", spec, "gpu")
            cursor.fetchone.return_value = pool
        else:
            assert params == ("gpu",)
            cursor.fetchone.return_value = LedgerRow(total_slots=active, paired_slots=0)
        return cursor

    db.execute.side_effect = execute
    assert scheduler.pool_blocker(request) == expected
    assert "FOR UPDATE" not in db.execute.call_args_list[0].args[0]
    db.reset_mock()
    if expected:
        with pytest.raises(ActivePoolFull, match=expected):
            scheduler.reserve_active(request)
    else:
        scheduler.reserve_active(request)
    assert "FOR UPDATE" in db.execute.call_args_list[0].args[0]


def test_uncalibrated_pool_distinguishes_legacy_and_dedicated_time_slicing():
    from local_platform.cluster_execution.ledger.postgres_attempts import LedgerRow
    from local_platform.cluster_execution.ledger.scheduling import SchedulingRepository

    db = Mock()
    def execute(sql, params):
        cursor = Mock()
        if "execution_pools" in sql:
            cursor.fetchone.return_value = dict(demand=1, active_capacity=1, gpu_profile_digests=None, storage_ok=True, calibrated=False,
                                               exclusive_gpu_capacity=None, paired_gpu_capacity=None)
        else:
            cursor.fetchone.return_value = LedgerRow(total_slots=0, paired_slots=0)
        return cursor
    db.execute.side_effect = execute
    scheduler = SchedulingRepository(db)
    task = {"pool_id": "gpu", "profile_digest": "frozen", "spec": json.dumps({"profile_id": "legacy"})}
    assert scheduler.pool_blocker(task) is None
    task["spec"] = json.dumps({"profile_snapshot": {"gpu_class": {"sharing": "paired-time-slicing"}}})
    assert scheduler.pool_blocker(task, lock=True) == "GPU_PROFILE_NOT_SIZED"
    with pytest.raises(json.JSONDecodeError):
        scheduler.pool_blocker({**task, "spec": "invalid"})


def test_apply_writes_only_the_live_scoped_capacity(tmp_path, monkeypatch, capsys):
    from scripts.dev import configure_cluster_pools as tool

    config = tmp_path / "values.json"
    profile = ClusterProfile("cpu", "cap@sha256:" + "1" * 64, ("cpu.probe",), Resources(1, 512, 0, 1024))
    config.write_text(json.dumps({"clusterConfiguration": site_configuration(profile),
                                  "namespaceQuota": {"pods": "2"}}))
    kube = Mock(return_value=json.dumps({"items": [pool_node("one"), pool_node("two")]}))
    monkeypatch.setattr(tool.subprocess, "check_output", kube)
    db = Mock(transaction=nullcontext)
    db.execute.return_value.fetchall.return_value = [
        ("cpu", 16, None, False, None, None, None, None), ("gpu", 8, None, False, None, None, None, None),
    ]
    monkeypatch.setattr(tool, "connect", lambda _: nullcontext(db))
    args = ["sizing", "--kubeconfig", "test-only", "--config", str(config), "--max-cpu-jobs", "1",
            "--reserve-cpu", "2", "--reserve-memory-mib", "2048", "--apply-to", "no-such-credential"]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit, match="2"):
        tool.main()
    kube.assert_not_called()
    db.execute.assert_not_called()
    monkeypatch.setattr(sys, "argv", [*args, "--node-selector", "pool=batch"])
    schema = Mock(side_effect=RuntimeError("incompatible schema"))
    monkeypatch.setattr(tool, "require_schema", schema)
    with pytest.raises(RuntimeError, match="incompatible schema"):
        tool.main()
    schema.assert_called_once_with(db)
    db.execute.assert_not_called()
    kube.reset_mock()
    schema.side_effect = None
    tool.main()
    kube.assert_called_once_with(["kubectl", "--kubeconfig", "test-only", "get", "nodes", "-l", "pool=batch", "-o", "json"])
    report = json.loads(capsys.readouterr().out)
    assert report["previous_capacity"] == {"cpu": 16, "gpu": 8}
    assert report["configuration_check"] == "cluster-configuration"
    assert report["active_capacity"] == {"cpu": 1, "gpu": 0}
    assert report["previous_gpu_profile_digests"] is None
    assert report["previous_serial_gpu"] is report["serial_gpu"] is False
    update = ("UPDATE execution_pools SET active_capacity=%s,gpu_profile_digests=%s,serial_gpu=%s,"
              "exclusive_gpu_capacity=%s,paired_gpu_capacity=%s,gpu_node_bindings=%s::jsonb,"
              "gpu_node_slots=%s::jsonb WHERE id=%s")
    assert db.execute.call_args_list[1:] == [call(update, (1, None, False, None, None, None, None, "cpu")),
                                           call(update, (0, [], False, 0, 0, "{}", "{}", "gpu"))]
