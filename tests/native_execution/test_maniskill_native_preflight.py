import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from local_platform.maniskill_execution import preflight

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = "maniskill-ppo-checkpoints.v1"
BINDING = "test-checkpoint"


def test_tree_identity_reads_changed_bytes_even_when_size_and_mtime_are_restored(tmp_path):
    mesh = tmp_path / "mesh.obj"
    mesh.write_bytes(b"first mesh")
    before = mesh.stat()
    first = preflight.tree_identity(tmp_path)
    mesh.write_bytes(b"other mesh")
    os.utime(mesh, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert mesh.stat().st_size == before.st_size
    assert preflight.tree_identity(tmp_path)["sha256"] != first["sha256"]
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__/ignored.pyc").write_bytes(b"cache")
    second = preflight.tree_identity(tmp_path)
    (tmp_path / "__pycache__/ignored.pyc").write_bytes(b"new cache")
    assert preflight.tree_identity(tmp_path) == second


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_native_tree_rejects_links_to_unbound_installed_content(tmp_path, kind):
    root = tmp_path / "tree"
    root.mkdir()
    other = tmp_path / "other"
    if kind == "directory":
        other.mkdir()
        (other / "input").write_bytes(b"data")
    else:
        other.write_bytes(b"data")
    (root / "link").symlink_to(other, target_is_directory=kind == "directory")
    with pytest.raises(ValueError):
        preflight.tree_identity(root)


@pytest.fixture
def native_project(tmp_path, monkeypatch):
    def artifact(name, body=b"fixed input"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return {"path": name, "sha256": hashlib.sha256(body).hexdigest(), "size_bytes": len(body)}
    specification = json.loads((ROOT / "config/runtime-specs/maniskill/native-evaluation.json").read_text())
    artifact("config/runtime-specs/maniskill/native-evaluation.json", json.dumps(specification).encode())
    binding = {"id": BINDING, "task_id": "native-task", "robot_ids": ["native-robot"],
               "checkpoint": artifact(".models/native/weights.pt"),
               "metadata": artifact(".models/native/metadata.json")}
    catalog = {"checkpoints": [binding], "physx_library": artifact(".runtimes/assets/maniskill/physx/library.so")}
    artifact(preflight.CATALOG, json.dumps(catalog).encode())
    artifact("config/runtime-specs/maniskill/tasks.json", json.dumps({"tasks": [{"id": "native-task",
        "task_assets": [], "robot_assets": {"native-robot": [{"path": "data/robots/native-robot"}]}}]}).encode())
    artifact(".runtimes/assets/maniskill/data/robots/native-robot/mesh.obj")
    for name in specification["native_package_trees"]:
        artifact(f".runtimes/envs/maniskill/lib/python3.12/site-packages/{name}/native.py")
    # Real platform code bytes; the fixed specification inputs above stay synthetic.
    for name in preflight.implementation_sources():
        if name.startswith("local_platform/"):
            artifact(name, (ROOT / name).read_bytes())
    artifact("scripts/lib/runtime_paths.sh", (ROOT / "scripts/lib/runtime_paths.sh").read_bytes())
    monkeypatch.setattr(preflight, "get_protocol", lambda _: {"sha256": "protocol", "configurations": [{"id": BINDING}]})
    monkeypatch.setattr(preflight, "inspect_sources", lambda *a, **kw: {"all_listed_files_match": True, "files": []})
    monkeypatch.setattr(preflight, "inspect_interpreter", lambda *a: {"python_version": "3.12.14"})
    monkeypatch.setattr(preflight, "driver_identity", lambda: {"fixture": True})
    return tmp_path


def freeze(root):
    return preflight.freeze(root, protocol_id=PROTOCOL, configurations=[BINDING])


def test_real_asset_changes_invalidate_frozen_identity_without_metadata_edits(native_project):
    first = freeze(native_project)
    assert not first["native_execution_validated"] and not first["official_score_available"]
    mesh = native_project / ".runtimes/assets/maniskill/data/robots/native-robot/mesh.obj"
    mesh.write_bytes(b"changed actual robot asset")
    second = freeze(native_project)
    assert second["sha256"] != first["sha256"]
    assert second["bindings"] == first["bindings"]
    (native_project / ".local-data").mkdir()
    (native_project / ".local-data/unrelated.log").write_text("unrelated task")
    assert freeze(native_project) == second


def test_incomplete_assets_and_mutated_checkpoint_are_never_ready(native_project):
    marker = native_project / ".runtimes/assets/maniskill/data/robots/native-robot/.sim-platform-incomplete"
    marker.touch()
    with pytest.raises(ValueError, match="incomplete"):
        freeze(native_project)
    marker.unlink()
    (native_project / ".models/native/weights.pt").write_bytes(b"different weight")
    with pytest.raises(ValueError, match="identity"):
        freeze(native_project)


def test_pinned_source_mismatch_blocks_before_collecting_runtime_assets(native_project, monkeypatch):
    monkeypatch.setattr(preflight, "inspect_sources", lambda *a, **kw: {
        "all_listed_files_match": False, "files": [{"path": "ppo.py", "status": "mismatch"}]})
    with pytest.raises(ValueError, match="ppo.py"):
        freeze(native_project)


def test_interpreter_rejects_another_environments_import_path(tmp_path, monkeypatch):
    environment = tmp_path / ".runtimes/envs/maniskill"
    environment.mkdir(parents=True)
    base = tmp_path / ".runtimes/python/base"
    base.mkdir(parents=True)
    paths = {"prefix": str(environment), "base_prefix": str(base),
             "path": [str(tmp_path / ".runtimes/envs/isaaclab/lib/python3.12/site-packages")]}
    monkeypatch.setattr(preflight, "runtime_identity", lambda p: {
        "python": str(p), "python_version": "3.12.14", "versions": {}, "metadata_files": []})
    monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **kw:
        subprocess.CompletedProcess(a[0], 0, json.dumps(paths), ""))
    with pytest.raises(ValueError, match="outside its independent environment"):
        preflight.inspect_interpreter(tmp_path, {"python_version": "3.12.14", "packages": {}})


def test_preflight_binds_separate_code_and_runtime_roots(native_project, tmp_path, monkeypatch):
    installation = tmp_path / "installation"
    installation.mkdir()
    for name in (".runtimes", ".models"):
        (native_project / name).rename(installation / name)
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(installation))
    inspected = []
    monkeypatch.setattr(preflight, "inspect_interpreter", lambda root, _: inspected.append(root) or {})
    roots = []
    monkeypatch.setattr(preflight, "inspect_sources", lambda _, value, **kw:
                        roots.append(value) or {"all_listed_files_match": True, "files": []})
    first = freeze(native_project)
    assert first["code_root"] == str(native_project)
    assert first["runtime_root"] == str(installation)
    assert inspected == [installation]
    assert roots[0]["platform"] == native_project
    assert roots[0]["maniskill_ppo"].is_relative_to(installation)
    code = native_project / "local_platform/maniskill_execution/process.py"
    code.write_bytes(code.read_bytes() + b"\n# Changed execution code\n")
    second = freeze(native_project)
    assert second["sha256"] != first["sha256"]
    asset = installation / ".runtimes/assets/maniskill/data/robots/native-robot/mesh.obj"
    asset.write_bytes(b"Changed robot asset")
    third = freeze(native_project)
    assert third["sha256"] != second["sha256"]
    (installation / ".models/native/weights.pt").write_bytes(b"Changed fixed weights")
    with pytest.raises(ValueError, match="identity"):
        freeze(native_project)


def test_empty_runtime_root_is_not_an_implicit_working_directory(native_project, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", "")
    with pytest.raises(ValueError, match="installation directory"):
        freeze(native_project)
