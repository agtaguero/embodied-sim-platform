"""Catalog admission boundaries, without importing any native simulator.

Package inventories/GPU discovery are synthetic. Source verification is tested
separately from its catalog wiring; no native environment or Git process runs.
"""
from __future__ import annotations

import builtins
import copy

import pytest

from local_platform import runtimes
from local_platform.runners import isaaclab, libero


LAB_PACKAGES = {
    "isaacsim": "6.2.0.0", "newton": "1.6.1", "warp-lang": "1.17.0",
    "isaaclab": "27.2.0", "isaaclab-tasks": "25.1.0",
    "isaaclab-newton": "0.1.0", "isaaclab-physx": "0.1.0",
    "numpy": "2.2.6", "gymnasium": "1.2.3", "torch": "2.11.0",
}
LIBERO_PACKAGES = {"libero": "0.1.0", "robosuite": "1.4.0", "mujoco": "2.3.7", "numpy": "1.26.4"}
PINNED_LAB = {key: LAB_PACKAGES[key] for key in ("isaacsim", "newton", "warp-lang", "isaaclab", "isaaclab-tasks")}


def runtime(identifier, packages, available=True):
    return {"id": identifier, "python": f"/isolated/{identifier}/bin/python", "python_version": "3.12.0",
            "available": available, "packages": dict(packages), "reason": "" if available else "interpreter unavailable"}


def benchmark(catalog, identifier):
    return next(item for item in catalog if item["id"] == identifier)


def backend(catalog, identifier, selected):
    return next(item for item in benchmark(catalog, identifier)["backends"] if item["id"] == selected)


@pytest.fixture(autouse=True)
def forbid_native_imports(monkeypatch):
    original = builtins.__import__
    forbidden = {"isaacsim", "isaaclab", "isaaclab_tasks", "isaaclab_newton", "isaaclab_physx",
                 "mujoco", "robosuite", "libero", "torch", "sapien", "gymnasium"}

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name.split(".", 1)[0] in forbidden:
            pytest.fail(f"Runtime admission must not import a native package: {name}")
        return original(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded)


@pytest.fixture
def catalog_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(runtimes, "ROOT", tmp_path)
    directories = {
        "lab_source": tmp_path / ".runtimes/isaaclab-source/source/isaaclab",
        "lab_assets": tmp_path / ".runtimes/isaaclab-assets",
        "libero_init": tmp_path / ".runtimes/libero-source/libero/libero/init_files",
    }
    for path in directories.values():
        path.mkdir(parents=True)
    state = {
        "inventory": [runtime("local", {"numpy": "2.2.6", "gymnasium": "1.4.0", "mujoco": "3.16.0"}),
                      runtime("isaaclab", LAB_PACKAGES), runtime("libero", LIBERO_PACKAGES)],
        "gpu": {"available": True, "devices": [{"name": "test GPU", "memory_mb": 4096}], "reason": ""},
        "source_errors": {}, "directories": directories,
    }
    monkeypatch.setattr(runtimes, "_inventory", lambda config: copy.deepcopy(state["inventory"]))
    monkeypatch.setattr(runtimes, "_gpu", lambda freshness: dict(state["gpu"]))
    # Positive catalog fixtures represent source_identity already verified. The
    # helper's error propagation/cache are exercised with its real implementation below.
    monkeypatch.setattr(runtimes, "_source_reason", lambda name, freshness: state["source_errors"].get(name, ""), raising=False)
    return state


def test_pinned_isaaclab_admits_each_explicit_backend(catalog_environment, tmp_path):
    catalog = runtimes.get_catalog({})
    lab = benchmark(catalog, "isaaclab")
    assert {item["id"] for item in lab["backends"]} == {"physx", "newton"}
    for item in lab["backends"]:
        assert item["available"] is True
        assert item["runtime_id"] == "isaaclab"
        assert item["python"] == "/isolated/isaaclab/bin/python"
        assert not item["reason"]
        assert {name: item["versions"][name] for name in PINNED_LAB} == PINNED_LAB
        spec = {"benchmark_id": "isaaclab", "task_id": lab["tasks"][0]["id"], "backend_id": item["id"], "policy_id": "random"}
        original = dict(spec)
        command = runtimes.build_command(spec, tmp_path / "run", {})
        assert command[0] == "/isolated/isaaclab/bin/python"
        assert spec == original, "Selecting a backend must not rewrite the requested backend"


@pytest.mark.parametrize("package", PINNED_LAB)
@pytest.mark.parametrize("replacement", [None, "different_patch"])
def test_isaaclab_rejects_missing_or_mismatched_pinned_distribution(catalog_environment, package, replacement):
    packages = catalog_environment["inventory"][1]["packages"]
    if replacement is None:
        packages.pop(package)
    else:
        packages[package] = {"isaacsim": "6.2.1.0", "newton": "1.6.2", "warp-lang": "1.17.1",
                             "isaaclab": "27.2.1", "isaaclab-tasks": "25.1.1"}[package]
    for item in benchmark(runtimes.get_catalog({}), "isaaclab")["backends"]:
        assert item["available"] is False
        assert item["runtime_id"] == "isaaclab"
        assert item["reason"]


@pytest.mark.parametrize("package", ["isaaclab-newton", "isaaclab-physx"])
def test_isaaclab_backend_distributions_are_required(catalog_environment, package):
    catalog_environment["inventory"][1]["packages"].pop(package)
    # The registered runner queries both distributions and can use the PhysX
    # renderer with Newton. A partial Lab installation cannot be marked ready.
    for item in benchmark(runtimes.get_catalog({}), "isaaclab")["backends"]:
        assert item["available"] is False
        assert item["reason"]


@pytest.mark.parametrize("directory", ["lab_source", "lab_assets"])
def test_isaaclab_requires_source_and_asset_directories(catalog_environment, directory):
    catalog_environment["directories"][directory].rmdir()
    for item in benchmark(runtimes.get_catalog({}), "isaaclab")["backends"]:
        assert item["available"] is False
        assert item["reason"]


@pytest.mark.parametrize("source_error", ["pinned source revision differs", "official asset missing or modified"])
def test_isaaclab_does_not_treat_existing_directories_as_verified_assets(catalog_environment, source_error):
    catalog_environment["source_errors"]["isaaclab"] = source_error
    for item in benchmark(runtimes.get_catalog({}), "isaaclab")["backends"]:
        assert item["available"] is False
        assert source_error in item["reason"]


@pytest.mark.parametrize("availability", ["missing", "unavailable", "wrong_runtime_id"])
def test_isaaclab_never_substitutes_a_base_sim_runtime(catalog_environment, availability):
    inventory = catalog_environment["inventory"]
    lab = inventory[1]
    if availability == "missing":
        inventory.remove(lab)
    elif availability == "unavailable":
        lab["available"] = False
    else:
        lab["id"] = "unregistered-lab"
    inventory.append(runtime("isaacsim-6.2", LAB_PACKAGES))
    catalog = runtimes.get_catalog({})
    assert backend(catalog, "physics-lab", "physx")["available"] is True
    for item in benchmark(catalog, "isaaclab")["backends"]:
        assert item["available"] is False
        assert item["runtime_id"] == "isaaclab"


def test_no_gpu_blocks_lab_backends_without_cpu_fallback(catalog_environment, tmp_path):
    catalog_environment["gpu"] = {"available": False, "devices": [], "reason": "GPU denied in test"}
    catalog = runtimes.get_catalog({})
    assert backend(catalog, "mujoco", "mujoco")["available"] is True
    lab = benchmark(catalog, "isaaclab")
    for item in lab["backends"]:
        assert item["available"] is False
        assert "GPU denied in test" in item["reason"]
        assert item["runtime_id"] == "isaaclab"
        with pytest.raises(ValueError, match="GPU denied in test"):
            runtimes.build_command({"benchmark_id": "isaaclab", "task_id": lab["tasks"][0]["id"],
                "backend_id": item["id"], "policy_id": "zero"}, tmp_path / "run", {})


def test_pinned_libero_uses_its_compatible_runtime_not_modern_mujoco(catalog_environment, tmp_path):
    catalog = runtimes.get_catalog({})
    item = backend(catalog, "libero", "mujoco")
    assert item["available"] is True
    assert item["runtime_id"] == "libero"
    assert item["versions"]["robosuite"] == "1.4.0"
    assert item["versions"]["mujoco"] == "2.3.7"
    task = benchmark(catalog, "libero")["tasks"][0]["id"]
    command = runtimes.build_command({"benchmark_id": "libero", "task_id": task,
        "backend_id": "mujoco", "policy_id": "random"}, tmp_path / "run", {})
    assert command[0] == "/isolated/libero/bin/python"
    assert backend(catalog, "mujoco", "mujoco")["versions"]["mujoco"] == "3.16.0"


@pytest.mark.parametrize("package,replacement", [
    ("robosuite", "1.5.2"), ("robosuite", "1.4.1"), ("mujoco", "3.16.0"), ("mujoco", "2.3.6"),
    ("libero", None), ("robosuite", None), ("mujoco", None),
])
def test_libero_rejects_incompatible_or_missing_native_dependencies(catalog_environment, tmp_path, package, replacement):
    packages = catalog_environment["inventory"][2]["packages"]
    if replacement is None:
        packages.pop(package)
    else:
        packages[package] = replacement
    catalog = runtimes.get_catalog({})
    item = backend(catalog, "libero", "mujoco")
    assert item["available"] is False
    assert item["reason"]
    assert backend(catalog, "mujoco", "mujoco")["available"] is True
    with pytest.raises(ValueError):
        runtimes.build_command({"benchmark_id": "libero", "task_id": benchmark(catalog, "libero")["tasks"][0]["id"],
            "backend_id": "mujoco", "policy_id": "random"}, tmp_path / "run", {})


@pytest.mark.parametrize("problem", ["missing_runtime", "unavailable_runtime", "missing_init_directory", "unverified_source"])
def test_libero_requires_installed_runtime_and_verified_reference_assets(catalog_environment, problem):
    if problem == "missing_runtime":
        catalog_environment["inventory"].pop(2)
    elif problem == "unavailable_runtime":
        catalog_environment["inventory"][2]["available"] = False
    elif problem == "missing_init_directory":
        catalog_environment["directories"]["libero_init"].rmdir()
    else:
        catalog_environment["source_errors"]["libero"] = "reference initial states are absent"
    item = backend(runtimes.get_catalog({}), "libero", "mujoco")
    assert item["available"] is False
    assert item["reason"]


@pytest.mark.parametrize("name,unsupported", [("isaaclab", "mujoco"), ("libero", "physx"), ("libero", "newton")])
def test_requested_backend_is_never_silently_replaced(catalog_environment, tmp_path, name, unsupported):
    item = benchmark(runtimes.get_catalog({}), name)
    assert any(entry["available"] for entry in item["backends"])
    with pytest.raises(ValueError, match="不支持所选物理后端"):
        runtimes.build_command({"benchmark_id": name, "task_id": item["tasks"][0]["id"],
            "backend_id": unsupported, "policy_id": "random"}, tmp_path / "run", {})


def test_empty_inventory_never_claims_an_installed_runtime(catalog_environment):
    catalog_environment["inventory"] = []
    for item in runtimes.get_catalog({}):
        assert all(not entry["available"] and entry["reason"] for entry in item["backends"])


def test_absent_python_is_not_probed_or_reported_available(tmp_path, monkeypatch):
    monkeypatch.setattr(runtimes.subprocess, "run", lambda *a, **k: pytest.fail("Missing Python must not start a subprocess"))
    probe = runtimes._probe_python(str(tmp_path / "not-installed/bin/python"), 123)
    assert probe["available"] is False
    assert probe["packages"] == {}
    assert probe["reason"]


@pytest.mark.parametrize("name,module", [("isaaclab", isaaclab), ("libero", libero)])
def test_source_reason_verifies_once_per_freshness_bucket_and_surfaces_failures(monkeypatch, name, module):
    helper = runtimes._source_reason
    helper.cache_clear()
    calls = []
    def verified():
        calls.append(name)
        return {"revision": "verified-test-revision"}
    monkeypatch.setattr(module, "source_identity", verified)
    try:
        assert helper(name, 9001) == ""
        assert helper(name, 9001) == ""
        assert calls == [name]
        assert helper(name, 9002) == ""
        assert calls == [name, name]
        def missing():
            raise RuntimeError("fixture source or official asset missing")
        monkeypatch.setattr(module, "source_identity", missing)
        reason = helper(name, 9003)
        assert "fixture source or official asset missing" in reason
    finally:
        helper.cache_clear()
