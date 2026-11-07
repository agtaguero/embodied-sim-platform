"""Behavioral checks for offline environment isolation and rollback boundaries."""
from __future__ import annotations

import csv
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

SPEC = importlib.util.spec_from_file_location("isolate_runtime_environments", Path(__file__).resolve().parents[1] / "scripts/dev/isolate_runtime_environments.py")
isolation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(isolation)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".sim-platform-root").touch()
    python = root / ".runtimes/python/cpython-3.11/bin/python3.11"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"independent-python-base")
    python.chmod(0o755)
    return root


def environment(root, name, *, layout="envs"):
    path = root / ".runtimes" / layout / name if layout else root / ".runtimes" / name
    site = path / "lib/python3.11/site-packages"
    site.mkdir(parents=True)
    (path / "bin").mkdir()
    base = root / ".runtimes/python/cpython-3.11/bin"
    (path / "pyvenv.cfg").write_text(f"home = {base}\nversion = 3.11.16\ninclude-system-site-packages = false\n")
    (path / "bin/python").symlink_to(base / "python3.11")
    return path, site


def package(env, name, version, files):
    site = env / "lib/python3.11/site-packages"
    info = site / f"{name}-{version}.dist-info"
    info.mkdir()
    record = []
    for relative, content in files.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        record.append([relative, "", str(len(content))])
    metadata = f"Name: {name}\nVersion: {version}\n"
    (info / "METADATA").write_text(metadata)
    record.append([f"{info.name}/METADATA", "", str(len(metadata))])
    record.append([f"{info.name}/RECORD", "", ""])
    with (info / "RECORD").open("w", newline="") as stream:
        csv.writer(stream).writerows(record)


def apply(plan, tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "_active_references", lambda paths: [])
    return isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "journal.jsonl")


def test_overlay_preserves_versions_libs_and_unregistered_files(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "maniskill")
    target, site = environment(project, "generation-maniskill")
    package(donor, "numpy", "2.5", {"numpy/__init__.py": "old", "numpy.libs/a.so": "old-lib"})
    package(donor, "torch", "2.9", {"torch/__init__.py": "torch"})
    package(target, "numpy", "1.26", {"numpy/__init__.py": "new", "numpy.libs/a.so": "new-lib"})
    (donor_site / "numpy/extra-unregistered.py").write_text("old-extra")
    (donor_site / "unregistered_runtime_data.json").write_text("data")
    (site / "generation-base.pth").write_text(str(donor_site) + "\n")
    (donor / "bin/torchrun").write_text(f"#!{donor}/bin/python\nprint('run')\n")
    (donor / "bin/torchrun").chmod(0o755)
    before = (site / "numpy/__init__.py").read_bytes()
    plan = isolation.build_environment_plan(project, target)
    assert plan["changed"] and (site / "generation-base.pth").exists()
    assert (site / "numpy/__init__.py").read_bytes() == before
    result = apply(plan, tmp_path, monkeypatch)
    assert (site / "numpy/__init__.py").read_text() == "new"
    assert (site / "numpy.libs/a.so").read_text() == "new-lib"
    assert not (site / "numpy-2.5.dist-info").exists()
    assert not (site / "numpy/extra-unregistered.py").exists()
    assert (site / "torch/__init__.py").read_text() == "torch"
    assert (site / "unregistered_runtime_data.json").read_text() == "data"
    assert not (site / "generation-base.pth").exists()
    assert (target / "bin/torchrun").read_text().startswith(f"#!{target}/bin/python\n")
    assert Path(result["backup"]).is_dir()
    assert (Path(result["backup"]) / "lib/python3.11/site-packages/generation-base.pth").exists()
    assert (site / "torch/__init__.py").stat().st_ino != (donor_site / "torch/__init__.py").stat().st_ino
    assert not isolation.build_environment_plan(project, target)["changed"]


def test_plain_overlay_does_not_replay_donor_editable_hook(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "policy-pi05")
    target, site = environment(project, "policy-pi05-robocasa")
    package(donor, "jax", "0.5", {"jax/__init__.py": "jax"})
    (donor_site / "wrong-openpi.pth").write_text(str(project / ".runtimes/sources/openpi-source/src") + "\n")
    (site / "robocasa-base.pth").write_text(str(donor_site))
    apply(isolation.build_environment_plan(project, target), tmp_path, monkeypatch)
    assert not (site / "wrong-openpi.pth").exists()
    assert not (site / "robocasa-base.pth").exists()


def test_alias_materializes_independent_environment(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "robocasa")
    package(donor, "mujoco", "3.3", {"mujoco/__init__.py": "mujoco"})
    target = donor.parent / "generation-robocasa"
    target.symlink_to(donor.name)
    result = apply(isolation.build_environment_plan(project, target), tmp_path, monkeypatch)
    assert not target.is_symlink()
    assert Path(result["backup"]).is_symlink()
    assert (target / "lib/python3.11/site-packages/mujoco/__init__.py").stat().st_ino != (donor_site / "mujoco/__init__.py").stat().st_ino
    assert not isolation.build_environment_plan(project, target)["changed"]


def test_interpreter_binding_detaches_from_libero(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "libero", layout="")
    target, site = environment(project, "generation-libero", layout="")
    package(donor, "numpy", "1.22", {"numpy/__init__.py": "np"})
    (target / "pyvenv.cfg").write_text(f"home = {donor}/bin\nversion = 3.11.16\ninclude-system-site-packages = false\ncommand = {donor}/bin/python -m venv {target}\n")
    (target / "bin/python").unlink()
    (target / "bin/python").symlink_to(donor / "bin/python")
    (site / "generation-base.pth").write_text(str(donor_site))
    apply(isolation.build_environment_plan(project, target), tmp_path, monkeypatch)
    assert donor not in (target / "bin/python").resolve().parents
    assert str(donor) not in (target / "pyvenv.cfg").read_text()
    assert "command =" not in (target / "pyvenv.cfg").read_text()


def test_shared_inode_is_detached_without_changing_bytes(project, tmp_path, monkeypatch):
    first, first_site = environment(project, "generation-robocasa-mimicgen")
    second, second_site = environment(project, "robocasa")
    package(first, "numpy", "2.2", {"numpy/__init__.py": "shared"})
    package(second, "numpy", "2.2", {"numpy/__init__.py": "shared"})
    (second_site / "numpy/__init__.py").unlink()
    os.link(first_site / "numpy/__init__.py", second_site / "numpy/__init__.py")
    plan = isolation.build_environment_plan(project, second)
    assert plan["detach_shared_inodes"]
    apply(plan, tmp_path, monkeypatch)
    assert (first_site / "numpy/__init__.py").stat().st_ino != (second_site / "numpy/__init__.py").stat().st_ino
    assert (second_site / "numpy/__init__.py").read_text() == "shared"
    assert not isolation.build_environment_plan(project, second)["changed"]


def test_changed_source_rejected_before_target_mutation(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "libero")
    target, site = environment(project, "generation-libero")
    package(donor, "numpy", "1", {"numpy/__init__.py": "original"})
    (site / "generation-base.pth").write_text(str(donor_site))
    plan = isolation.build_environment_plan(project, target)
    (donor_site / "numpy/__init__.py").write_text("changed")
    with pytest.raises(ValueError, match="inventory"):
        apply(plan, tmp_path, monkeypatch)
    assert (site / "generation-base.pth").exists()
    assert not (project / ".local-data/runtime-isolation-backups").exists()


def test_unknown_overlay_collision_is_rejected(project):
    donor, donor_site = environment(project, "libero")
    target, site = environment(project, "generation-libero")
    (site / "generation-base.pth").write_text(str(donor_site))
    (donor_site / "custom.py").write_text("parent")
    (site / "custom.py").write_text("overlay")
    with pytest.raises(ValueError, match="Unowned overlay file collision"):
        isolation.build_environment_plan(project, target)


def test_nested_parent_pth_requires_prior_isolation(project):
    base, base_site = environment(project, "base")
    donor, donor_site = environment(project, "libero")
    target, site = environment(project, "generation-libero")
    (donor_site / "parent.pth").write_text(str(base_site))
    (site / "generation-base.pth").write_text(str(donor_site))
    with pytest.raises(ValueError, match="Isolate donor first"):
        isolation.build_environment_plan(project, target)


def test_external_symlink_rejected(project):
    donor, donor_site = environment(project, "base")
    (donor_site / "hidden").symlink_to("/usr/lib")
    with pytest.raises(ValueError, match="escapes independent"):
        isolation.build_environment_plan(project, donor.parent / "new", donor)


def test_clone_keeps_fixed_source_editable_but_rejects_sibling(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "libero")
    source = project / ".runtimes/sources/libero-source"
    source.mkdir(parents=True)
    (donor_site / "source.pth").write_text(str(source))
    target = donor.parent / "new"
    apply(isolation.build_environment_plan(project, target, donor), tmp_path, monkeypatch)
    assert (target / "lib/python3.11/site-packages/source.pth").read_text() == str(source)


def test_failed_install_restores_original_environment(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "libero")
    target, site = environment(project, "generation-libero")
    (site / "generation-base.pth").write_text(str(donor_site))
    plan = isolation.build_environment_plan(project, target)
    original_rename = Path.rename
    def fail_stage(path, destination):
        if ".isolate-" in path.name:
            raise OSError("simulated rename failure")
        return original_rename(path, destination)
    monkeypatch.setattr(Path, "rename", fail_stage)
    with pytest.raises(OSError, match="simulated"):
        apply(plan, tmp_path, monkeypatch)
    assert (site / "generation-base.pth").exists()
    assert '"event":"original_restored"' in (tmp_path / "journal.jsonl").read_text()


def test_active_process_prevents_copy(project, tmp_path, monkeypatch):
    donor, _ = environment(project, "libero")
    plan = isolation.build_environment_plan(project, donor.parent / "new", donor)
    monkeypatch.setattr(isolation, "_active_references", lambda paths: [123])
    with pytest.raises(ValueError, match="Stop referencing"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "journal.jsonl")
    assert not (donor.parent / "new").exists()
    assert not (tmp_path / "journal.jsonl").exists()


def test_same_prefix_source_and_sibling_names_are_not_rewritten(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "policy-pi05")
    target = donor.parent / "policy-pi05-robocasa"
    source = project / ".runtimes/sources/policy-pi05-source"
    script = donor / "bin/run"
    script.write_text(f"#!{donor}/bin/python\nSOURCE='{source}'\n")
    apply(isolation.build_environment_plan(project, target, donor), tmp_path, monkeypatch)
    content = (target / "bin/run").read_text()
    assert content.startswith(f"#!{target}/bin/python\n")
    assert str(source) in content


def test_system_site_inheritance_is_rejected(project):
    donor, _ = environment(project, "base")
    cfg = donor / "pyvenv.cfg"
    cfg.write_text(cfg.read_text().replace("= false", "= true"))
    with pytest.raises(ValueError, match="inheritance is unsupported"):
        isolation.build_environment_plan(project, donor.parent / "new", donor)


def test_regular_overlay_python_can_replace_donor_link(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "maniskill")
    target, site = environment(project, "generation-maniskill")
    (target / "bin/python").unlink()
    (target / "bin/python").write_bytes(b"copied-python")
    (site / "generation-base.pth").write_text(str(donor_site))
    apply(isolation.build_environment_plan(project, target), tmp_path, monkeypatch)
    assert (target / "bin/python").is_symlink()
    assert "cpython-3.11" in os.readlink(target / "bin/python")


def test_different_regenerable_bytecode_is_not_a_source_collision(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "policy-pi05")
    target, site = environment(project, "policy-pi05-robocasa")
    for folder, cache in ((donor_site, "donor-cache"), (site, "overlay-cache")):
        (folder / "_virtualenv.py").write_text("shared-source")
        (folder / "__pycache__").mkdir()
        (folder / "__pycache__/_virtualenv.cpython-311.pyc").write_text(cache)
    (site / "robocasa-base.pth").write_text(str(donor_site))
    apply(isolation.build_environment_plan(project, target), tmp_path, monkeypatch)
    assert (site / "_virtualenv.py").read_text() == "shared-source"
    assert not (site / "__pycache__/_virtualenv.cpython-311.pyc").exists()
