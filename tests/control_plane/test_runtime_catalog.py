"""Active robotics catalog admission without importing simulators in the API."""
import builtins
import copy

import pytest
from local_platform import runtimes
from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, RETIRED_BENCHMARKS


@pytest.fixture
def admission(monkeypatch):
    required = {key: {package: "fixture-version" for package in definition[4]} for key, definition in runtimes.DEFINITIONS.items()}
    required["libero"].update(robosuite="1.4.0", mujoco="2.3.7")
    state = {"inventory": [{"id": key, "available": True, "reason": "", "python": f"/isolated/{key}/bin/python",
                            "python_version": "3.10.0", "packages": packages} for key, packages in required.items()], "status": {}}
    monkeypatch.setattr(runtimes, "_inventory", lambda config: copy.deepcopy(state["inventory"]))
    monkeypatch.setattr(runtimes, "_benchmark_status", lambda key, *args: copy.deepcopy(state["status"].get(key, {"reason": ""})))
    return state


def entry(catalog, key):
    return next(item for item in catalog if item["id"] == key)


def test_only_five_complete_robotics_manifests_are_in_active_catalog(admission, monkeypatch):
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name.split('.')[0] in {"mujoco", "libero", "sapien", "torch", "robocasa", "robosuite", "mani_skill", "simpler_env"}:
            pytest.fail(f"Native import in control plane: {name}")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    catalog = runtimes.get_catalog({})
    assert tuple(item["id"] for item in catalog) == ACTIVE_BENCHMARKS
    assert not RETIRED_BENCHMARKS.intersection(item["id"] for item in catalog)
    assert len(entry(catalog, "libero")["tasks"]) == 130
    assert len(entry(catalog, "robocasa")["tasks"]) == 365
    assert len(entry(catalog, "robotwin")["tasks"]) == 50
    assert len(entry(catalog, "maniskill")["tasks"]) >= 50
    for item in catalog:
        assert item["manifest_sha256"]
        assert all(task["id"] and task["native_id"] for task in item["tasks"])


@pytest.mark.parametrize("key", ACTIVE_BENCHMARKS)
def test_missing_private_runtime_never_uses_other_installed_interpreter(admission, key):
    admission["inventory"] = [row for row in admission["inventory"] if row["id"] != key]
    item = entry(runtimes.get_catalog({}), key)
    assert item["backends"][0]["available"] is False
    assert item["backends"][0]["runtime_id"] == key
    assert all(task["available"] is False for task in item["tasks"])


@pytest.mark.parametrize("key,package", [(key, package) for key in ACTIVE_BENCHMARKS for package in runtimes.DEFINITIONS[key][4]])
def test_missing_dependency_blocks_benchmark(admission, key, package):
    row = next(row for row in admission["inventory"] if row["id"] == key)
    row["packages"].pop(package)
    item = entry(runtimes.get_catalog({}), key)
    assert not item["backends"][0]["available"]
    assert item["backends"][0]["reason"]


@pytest.mark.parametrize("package,version", [("robosuite", "1.5.2"), ("mujoco", "3.3.0")])
def test_libero_rejects_incompatible_versions_before_native_probe(admission, package, version):
    next(row for row in admission["inventory"] if row["id"] == "libero")["packages"][package] = version
    item = entry(runtimes.get_catalog({}), "libero")
    assert not item["backends"][0]["available"]
    assert "固定" in item["backends"][0]["reason"]


@pytest.mark.parametrize("key", ACTIVE_BENCHMARKS)
def test_source_or_asset_failure_is_visible(admission, key):
    admission["status"][key] = {"reason": "pinned source or assets missing"}
    item = entry(runtimes.get_catalog({}), key)
    assert item["available_task_count"] == 0
    assert all(task["reason"] == "pinned source or assets missing" for task in item["tasks"])


def test_per_task_assets_do_not_hide_available_tasks_or_allow_invalid_submission(admission, tmp_path):
    first = runtimes.manifest("libero")["tasks"][0]["id"]
    admission["status"]["libero"] = {"reason": "", "tasks": {first: {"available": False, "reason": "initial state missing"}}}
    item = entry(runtimes.get_catalog({}), "libero")
    assert item["available_task_count"] == 129
    with pytest.raises(ValueError, match="initial state missing"):
        runtimes.build_command({"benchmark_id": "libero", "task_id": first, "backend_id": "mujoco", "policy_id": "zero"}, tmp_path, {})


@pytest.mark.parametrize("key", ACTIVE_BENCHMARKS)
def test_native_backend_cannot_be_replaced(admission, tmp_path, key):
    item = entry(runtimes.get_catalog({}), key)
    with pytest.raises(ValueError, match="不支持所选物理后端"):
        runtimes.build_command({"benchmark_id": key, "task_id": item["tasks"][0]["id"], "backend_id": "arbitrary-engine", "policy_id": "zero"}, tmp_path, {})


def test_absent_python_is_not_executed(tmp_path, monkeypatch):
    monkeypatch.setattr(runtimes.subprocess, "run", lambda *a, **k: pytest.fail("Missing Python was executed"))
    probe = runtimes._probe_python(str(tmp_path / "missing/bin/python"), 1)
    assert not probe["available"] and probe["reason"]
