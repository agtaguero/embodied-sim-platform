from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4
import json
import os

import pytest

from local_platform.cluster_execution.configuration import ClusterProfile, GPUClass
from local_platform.execution_capacity.resources import Resources
from scripts.dev.check_workstation_disk import check_mount
from scripts.dev.configure_cluster_pools import capacity_plan


def test_mount_checks_real_open_directory_identity_watermark_and_symlinks(tmp_path, monkeypatch):
    uuid = uuid4()
    dev = tmp_path.stat().st_dev
    entry = {
        "target": str(tmp_path),
        "source": "/dev/test-volume",
        "uuid": str(uuid),
        "fsroot": "/",
        "fstype": "ext4",
        "maj:min": f"{os.major(dev)}:{os.minor(dev)}",
        "options": "rw,nodev",
    }

    def find_mount(args, **kwargs):
        assert args[:5] == ["findmnt", "--kernel", "--json", "--mountpoint", str(tmp_path)]
        return SimpleNamespace(stdout=json.dumps({"filesystems": [entry]}))

    monkeypatch.setattr("scripts.dev.check_workstation_disk.subprocess.run", find_mount)
    directory = tmp_path / "objects"
    directory.mkdir()
    observation = check_mount(tmp_path, uuid, 1, 2**61, [directory])
    assert observation["below_warning"] and observation["available_bytes"] > 0
    with pytest.raises(ValueError, match="enrolled volume"):
        check_mount(tmp_path, uuid, 1, 2, [tmp_path.parent])
    with pytest.raises(ValueError, match="watermark"):
        check_mount(tmp_path, uuid, 2**61, 2**62)
    with pytest.raises(ValueError, match="identity"):
        check_mount(tmp_path, uuid4(), 1, 2)
    entry["options"] = "ro"
    with pytest.raises(ValueError, match="write mode"):
        check_mount(tmp_path, uuid, 1, 2)
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        check_mount(linked, uuid, 1, 2)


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
    for bad in (
        {"nvidia.com/gpu.sharing-strategy": "time-slicing"},
        {"nvidia.com/gpu.memory": "2048"},
        {"nvidia.com/gpu.count": "8"},
    ):
        invalid = deepcopy(first)
        invalid["metadata"]["labels"].update(bad)
        with pytest.raises(ValueError, match="GPU class"):
            capacity_plan([invalid], [cpu, gpu], 2, 3072, 2048)
