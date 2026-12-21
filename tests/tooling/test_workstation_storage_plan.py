"""Storage planning uses the sealed inventory, never hydrated business data."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

from local_platform.migration.snapshot import encoded
from scripts.dev import plan_workstation_storage as plan

GIB = 2**30
LAYOUT = Path(__file__).resolve().parents[2] / "config/kubernetes/workstation-storage.example.json"


@pytest.fixture
def inputs(monkeypatch):
    manifest = {
        "schema": "sim-platform-domain-snapshot.v1",
        "files": [
            {"path": "d/a", "sha256": "a" * 64, "bytes": 12 * GIB, "kind": "artifact"},
            {"path": "d/b", "sha256": "a" * 64, "bytes": 12 * GIB, "kind": "artifact"},
            {"path": "g/c", "sha256": "b" * 64, "bytes": 14, "kind": "document"},
        ],
    }
    manifest["sha256"] = sha256(encoded(manifest)).hexdigest()
    layout = json.loads(LAYOUT.read_bytes())
    req = {"cpu_slots": 1, "memory_mib": 1024, "ephemeral_storage_mib": 8192, "gpu_memory_mib": 0}
    values = {
        "controllerDataClaim": "test-pvc",
        "workloadNamespace": "jobs",
        "replicas": {"api": 2, "orchestrator": 1, "web": 1},
        "resources": {name: {"limits": {"ephemeral-storage": "1Gi"}} for name in plan.ROLES},
        "workerQuota": {"priorityClasses": ["batch"], "hard": {"pods": 2}},
        "namespaceQuota": {"requests.ephemeral-storage": "14Gi"},
        "clusterConfiguration": {"artifact_backend": "s3", "namespace": "jobs", "profiles": [
            {"resources": req, "placement": {"priorityClassName": "batch"}}]},
    }
    stats = {"fast": 600 * GIB, "cold": 4096 * GIB}

    def observation(path, uuid, stop, warn):
        role = "fast" if path == Path("/") else "cold"
        assert uuid == layout["volumes"][role]["uuid"] and stop < warn
        return {"uuid": uuid, "device": role, "source": "block-" + role, "available_bytes": stats[role]}

    monkeypatch.setattr(plan, "inspect_mount", observation)
    monkeypatch.setattr(plan, "physical_disks", lambda device: {device})
    return manifest, values, layout, stats


def test_snapshot_header_only_and_distinct_usage_by_path_and_content(inputs, tmp_path, monkeypatch, capsys):
    manifest, values, layout, stats = inputs
    (tmp_path / "snapshot.json").write_bytes(encoded(manifest))
    (tmp_path / "values").write_bytes(encoded(values))
    (tmp_path / "layout").write_bytes(encoded(layout))
    monkeypatch.setattr(sys, "argv", [
        "plan", "--vault", str(tmp_path), "--values", str(tmp_path / "values"), "--layout", str(tmp_path / "layout")])
    assert plan.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["within_budget"] and not result["admission"] and not result["payloads_checked"]
    assert result["mode"] == "restore" and result["snapshot_sha256"] == manifest["sha256"]
    assert result["within_budget_if_drained"]
    assert result["files"]["controller_bytes"] == 24 * GIB
    assert result["files"]["object_bytes"] == 12 * GIB + 14
    assert result["files"]["controller_unique_bytes"] == 12 * GIB
    assert result["ephemeral_bytes"]["worker_budget"] == 14 * GIB
    ssd = result["volumes"]["fast"]
    idle = stats["fast"] - ssd["fixed_budget_bytes"] - 4 * GIB
    assert ssd["free_after_budget_bytes"] == {
        "idle": idle, "drained_rollout": idle - 4 * GIB,
        "jobs": idle - 14 * GIB, "overlap": idle - 18 * GIB,
    }
    stats["fast"] = 425 * GIB
    assert plan.main() == 1
    ssd = json.loads(capsys.readouterr().out)["volumes"]["fast"]
    assert ssd["needed_to_stop_bytes"] > 0
    assert ssd["needed_to_warning_bytes"] - ssd["needed_to_stop_bytes"] == 50 * GIB
    manifest["files"].pop()
    (tmp_path / "snapshot.json").write_bytes(encoded(manifest))
    with pytest.raises(SystemExit, match="2"):
        plan.main()
    assert "manifest digest" in capsys.readouterr().err


def test_small_claim_and_shared_backup_disk_are_reported_even_with_enough_free_space(inputs, monkeypatch):
    manifest, values, layout, stats = inputs
    before = deepcopy(values)
    layout["growth"]["controller"]["budget"] = "20Gi"
    layout["growth"]["objects"]["budget"] = "12Gi"
    layout["growth"]["backup"]["budget"] = "24Gi"
    monkeypatch.setattr(plan, "physical_disks", lambda device: {device, "common"})
    result = plan.project(manifest, values, layout)
    assert result["zone_shortfall_bytes"] == {"controller": 4 * GIB, "objects": 14, "backup": 8 * GIB + 14}
    assert result["backup_shares_disks_with"] == list(plan.ACTIVE)
    assert not result["within_budget"] and not result["within_budget_if_drained"] and values == before
    layout["volumes"]["cold"]["mount"] = "/"
    layout["volumes"]["cold"]["uuid"] = layout["volumes"]["fast"]["uuid"]
    with pytest.raises(ValueError, match="each filesystem"):
        plan.project(manifest, values, layout)


def test_empty_trial_requires_no_vault_and_keeps_the_overlap_gate(inputs, tmp_path, monkeypatch, capsys):
    _, values, layout, stats = inputs
    for zone in ("controller", "objects"):
        layout["growth"][zone]["budget"] = "8Gi"
    stats["fast"] = 466 * GIB
    (tmp_path / "values").write_bytes(encoded(values))
    (tmp_path / "layout").write_bytes(encoded(layout))
    common = ["plan", "--values", str(tmp_path / "values"), "--layout", str(tmp_path / "layout")]
    for invalid in ([], ["--empty", "--vault", str(tmp_path)]):
        monkeypatch.setattr(sys, "argv", common + invalid)
        with pytest.raises(SystemExit, match="2"):
            plan.main()
    monkeypatch.setattr(plan, "read_manifest", lambda _: pytest.fail("empty trials never open a vault"))
    monkeypatch.setattr(sys, "argv", common + ["--empty"])
    assert plan.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "empty" and result["snapshot_sha256"] is None
    assert not any(result["files"].values())
    assert result["minimum_bytes"] == {"controller": 0, "objects": 0, "backup": 8 * GIB}
    assert result["within_budget_if_drained"] and not result["within_budget"]
    assert not result["admission"] and not result["payloads_checked"]
    disk = result["volumes"]["fast"]
    assert disk["fixed_budget_bytes"] == 48 * GIB
    assert disk["required_free_to_warning_bytes"] == {
        "idle": 452 * GIB, "jobs": 466 * GIB, "drained_rollout": 456 * GIB, "overlap": 470 * GIB,
    }
    assert disk["shortfall_to_warning_bytes"] == {"idle": 0, "jobs": 0, "drained_rollout": 0, "overlap": 4 * GIB}
    assert disk["needed_to_warning_bytes"] == 4 * GIB
    stats["fast"] -= 51 * GIB
    result = plan.project(None, values, layout)
    assert not result["within_budget_if_drained"]
    assert result["volumes"]["fast"]["shortfall_to_stop_bytes"] == {
        "idle": 0, "jobs": GIB, "drained_rollout": 0, "overlap": 5 * GIB,
    }
    stats["fast"] = 300 * GIB
    assert plan.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert not (result["admission"] or result["within_budget"] or result["within_budget_if_drained"])
    disk = result["volumes"]["fast"]
    assert disk["shortfall_to_stop_bytes"]["jobs"] == 116 * GIB
    assert disk["shortfall_to_warning_bytes"]["overlap"] == 170 * GIB
    assert result["volumes"]["cold"]["needed_to_warning_bytes"] == 0
    stats["fast"] = 480 * GIB
    stats["cold"] = 1024 * GIB
    result = plan.project(None, values, layout)
    assert not result["within_budget_if_drained"] and not result["within_budget"]
    assert len(set(result["volumes"]["cold"]["required_free_to_warning_bytes"].values())) == 1


@pytest.mark.parametrize("group,key,limit", [
    ("workerQuota", "requests.ephemeral-storage", "8Gi"),
    ("workerQuota", "count/pods", 2),
    ("workerQuota", "requests.memory", "-1Gi"),
    ("namespaceQuota", "requests.nvidia.com/gpu", "0.5"),
    ("namespaceQuota", "count/pods", 0),
    ("namespaceQuota", "request.ephemeral-storage", "1Gi"),
])
def test_unusable_quotas_fail_even_with_another_valid_cap(inputs, group, key, limit):
    _, values, _, _ = inputs
    quota = values[group] if group == "namespaceQuota" else values[group]["hard"]
    quota[key] = limit
    with pytest.raises(ValueError):
        plan.workspace(values)


def test_scoped_quota_cannot_silently_omit_a_worker(inputs):
    _, values, _, _ = inputs
    values["namespaceQuota"].clear()
    assert plan.workspace(values)["worker_budget"] == 16 * GIB
    values["clusterConfiguration"]["profiles"][0]["placement"]["priorityClassName"] = "unrelated"
    with pytest.raises(ValueError, match="quota"):
        plan.workspace(values)
    values["namespaceQuota"]["pods"] = 1
    assert plan.workspace(values)["worker_budget"] == 8 * GIB
    values["namespaceQuota"] = {"count/pods": 2, "requests.nvidia.com/gpu": "0"}
    assert plan.workspace(values)["worker_budget"] == 16 * GIB
    values["namespaceQuota"]["limits.ephemeral-storage"] = "7Gi"
    with pytest.raises(ValueError, match="largest job"):
        plan.workspace(values)


@pytest.mark.parametrize("fault", [
    "mount", "negative", "missing", "kind", "size", "conflict", "duplicate", "empty", "volumes", "pods", "replicas",
    "unsafe", "bad_worker", "classes", "scope", "mixed_rows",
])
def test_incomplete_or_inconsistent_plans_are_refused(inputs, fault):
    manifest, values, layout, _ = inputs
    if fault == "mount":
        layout["growth"]["objects"]["volume"] = "unknown"
    elif fault == "negative":
        layout["growth"]["node"]["budget"] = "-1Gi"
    elif fault == "missing":
        layout["growth"].pop("backup")
    elif fault == "kind":
        manifest["files"][0]["kind"] = "external"
    elif fault == "size":
        manifest["files"][0]["bytes"] = True
    elif fault == "conflict":
        manifest["files"][0]["bytes"] = 12
    elif fault == "duplicate":
        manifest["files"].append(manifest["files"][0])
    elif fault == "empty":
        values["controllerDataClaim"] = ""
    elif fault == "volumes":
        values["clusterConfiguration"]["input_storage_classes"] = {"a": "fast"}
    elif fault == "pods":
        values["workerQuota"]["hard"]["pods"] = 0
    elif fault == "unsafe":
        manifest["files"][0]["path"] = "../a"
    elif fault == "classes":
        values["workerQuota"]["priorityClasses"] = [None]
    elif fault == "scope":
        values["workerQuota"].pop("priorityClasses")
    elif fault == "bad_worker":
        values["workerQuota"]["hard"]["pods"] = True
    elif fault == "mixed_rows":
        values["clusterConfiguration"]["profiles"][0]["resources"]["ephemeral_storage_mib"] = 0
    else:
        values["replicas"]["web"] = 0
    with pytest.raises(ValueError):
        plan.project(manifest, values, layout)
