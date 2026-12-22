"""Storage planning uses the sealed inventory, never hydrated business data."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import uuid4

import pytest

from local_platform.migration.snapshot import encoded
from local_platform.migration.workstation_guard import Guard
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
    for volume in layout["volumes"].values():
        volume["uuid"] = str(uuid4())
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
    assert result["minimum_bytes"] == {"controller": 0, "objects": 0, "backup": 8 * GIB,
                                       "data-service-margin": 4 * GIB}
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


@pytest.mark.parametrize("fault", ["split", "transient", "nil-uuid", "oversize", "no-margin", "wrong-margin-disk"])
def test_empty_pilot_requires_enrollable_storage_and_local_data_scratch(inputs, fault):
    _, values, layout, _ = inputs
    if fault == "split":
        layout["growth"]["objects"]["volume"] = "cold"
    elif fault == "transient":
        layout["ephemeral"] = "cold"
    elif fault == "nil-uuid":
        layout["volumes"]["fast"]["uuid"] = "0" * 32
    elif fault == "oversize":
        layout["volumes"]["cold"]["warning"] = 2**63
    elif fault == "no-margin":
        layout["growth"].pop("data-service-margin")
    else:
        layout["growth"]["data-service-margin"]["volume"] = "cold"
    with pytest.raises(ValueError):
        plan.project(None, values, layout)


def test_empty_service_limits_are_covered_once_even_before_service_scale_up(inputs):
    _, values, layout, _ = inputs
    margin = layout["growth"]["data-service-margin"]
    margin["budget"] = "4096Mi"
    exact = plan.project(None, values, layout)
    assert exact["within_budget"] and not exact["zone_shortfall_bytes"]
    assert exact["volumes"]["fast"]["fixed_budget_bytes"] == (16 + 8 + 64 + 48 + 4) * GIB
    margin["budget"] = 4 * GIB - 1
    short = plan.project(None, values, layout)
    assert not short["within_budget_if_drained"] and not short["within_budget"]
    assert short["zone_shortfall_bytes"] == {"data-service-margin": 1}


def test_restore_keeps_independent_placement_and_data_service_allowances(inputs):
    manifest, values, layout, _ = inputs
    layout["ephemeral"] = "cold"
    layout["growth"].pop("data-service-margin")
    result = plan.project(manifest, values, layout)
    assert result["within_budget"] and "data-service-margin" not in result["minimum_bytes"]
    assert result["volumes"]["fast"]["fixed_budget_bytes"] == (16 + 8 + 64 + 48) * GIB


@pytest.mark.parametrize("source", ["model", "evaluation", "generation"])
def test_extra_input_claim_needs_an_explicit_growth_budget(inputs, source):
    manifest, values, layout, _ = inputs
    config = values["clusterConfiguration"]
    if source == "model":
        config["model_input_claims"] = {"ppo": "shared-inputs", "rgb": "shared-inputs"}
        config["evaluation_input_replicas"] = {"ppo": {"model": "a" * 64}}
    elif source == "evaluation":
        config["evaluation_input_replicas"] = {"native": {"source": "a" * 64, "claim": "shared-inputs"}}
    else:
        config["generation_publication"] = {"claim": "shared-inputs", "recipes": {"demo": "v1"}}
        values["generationPublicationReadClaim"] = "control-read-view"
    for snapshot in (None, manifest):
        with pytest.raises(ValueError, match="input PVC"):
            plan.project(snapshot, values, layout)
    with pytest.raises(ValueError, match="input PVC"):
        plan.workspace(values)
    # The generation view lives in another namespace. Both names must bind to the same planned zone.
    layout["growth"]["cache"] = {"volume": "fast", "budget": "12Gi", "input_claim": "shared-inputs"}
    if source == "generation":
        for read in (None, "other"):
            if read:
                layout["growth"]["cache"]["read_claim"] = read
            with pytest.raises(ValueError, match="input PVC"):
                plan.project(None, values, layout)
        layout["growth"]["cache"]["read_claim"] = "control-read-view"
    assert Guard.from_layout(layout, 60).volume.int
    for snapshot in (None, manifest):
        result = plan.project(snapshot, values, layout)
        assert result["within_budget"]
        assert result["volumes"]["fast"]["fixed_budget_bytes"] == (144 + 12) * GIB
    layout["growth"]["cache"]["input_claim"] = "wrong"
    with pytest.raises(ValueError, match="input PVC"):
        plan.project(None, values, layout)


@pytest.mark.parametrize("fault", ["controller", "worker", "conflict", "model", "source", "ambiguous", "reuse"])
def test_ambiguous_or_missing_input_claims_cannot_reuse_an_unrelated_budget(inputs, fault):
    _, values, layout, _ = inputs
    config = values["clusterConfiguration"]
    config["model_input_claims"] = {"ppo": "model"}
    if fault == "reuse":
        layout["growth"]["node"]["input_claim"] = "model"
    else:
        layout["growth"]["cache"] = {"volume": "fast", "budget": "8Gi", "input_claim": "model"}
    if fault == "controller":
        values["generationPublicationReadClaim"] = "extra"
    elif fault == "worker":
        config["generation_publication"] = {"claim": "model", "recipes": {}}
    elif fault == "conflict":
        config["generation_publication"] = {"claim": "model", "recipes": {}}
        values["generationPublicationReadClaim"] = values["controllerDataClaim"]
        layout["growth"]["cache"]["read_claim"] = values["controllerDataClaim"]
    elif fault == "model":
        config["evaluation_input_replicas"] = {"other": {"model": "a" * 64}}
    elif fault == "source":
        config["evaluation_input_replicas"] = {"ppo": {"model": "b" * 64, "source": "a" * 64}}
    elif fault == "ambiguous":
        layout["growth"]["other"] = {"volume": "cold", "budget": "12Gi", "input_claim": "model"}
    with pytest.raises(ValueError, match="input PVC"):
        plan.project(None, values, layout)


@pytest.mark.parametrize("name", ["values", "layout"])
def test_duplicate_budget_keys_are_not_silently_overwritten(inputs, tmp_path, monkeypatch, name):
    _, values, layout, _ = inputs
    for filename, obj in (("values", values), ("layout", layout)):
        raw = json.dumps(obj)
        if filename == name:
            key = "pods" if name == "values" else "budget"
            raw = raw.replace(f'"{key}":', f'"{key}": 0, "{key}":', 1)
        (tmp_path / filename).write_text(raw)
    monkeypatch.setattr(sys, "argv", ["plan", "--empty", "--values", str(tmp_path / "values"),
                                      "--layout", str(tmp_path / "layout")])
    with pytest.raises(SystemExit, match="2"):
        plan.main()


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
