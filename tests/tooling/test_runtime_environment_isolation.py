"""Behavioral checks for offline environment isolation and rollback boundaries."""
from __future__ import annotations

import csv
import importlib.util
import json
import os
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("isolate_runtime_environments", Path(__file__).resolve().parents[2] / "scripts/dev/isolate_runtime_environments.py")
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
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report())
    return isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "journal.jsonl")


def idle_report(**changes):
    return {"host_init_visible": True, "referencing_pids": [],
            "inaccessible_same_user_pids": [], "other_user_pids": [], **changes}


def test_cache_hardlink_is_detached_without_changing_cache(project, tmp_path, monkeypatch):
    target, site = environment(project, "mimicgen")
    package(target, "example", "1.0", {"example/__init__.py": "original"})
    cached = project / ".cache/uv/example.py"
    cached.parent.mkdir(parents=True)
    installed = site / "example/__init__.py"
    os.link(installed, cached)
    original = cached.stat().st_ino
    plan = isolation.build_environment_plan(project, target)
    assert plan["changed"] and plan["detach_shared_inodes"]
    result = apply(plan, tmp_path, monkeypatch)
    assert result["changed"]
    assert cached.stat().st_ino == original and not installed.samefile(cached)
    assert not isolation.build_environment_plan(project, target)["changed"]
    installed.write_text("modified runtime")
    assert cached.read_text() == "original"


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
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report(referencing_pids=[123]))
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


@pytest.mark.parametrize("clone", [False, True])
def test_relative_sibling_pth_rejected_in_clone_and_noop(project, clone):
    donor, site = environment(project, "base")
    sibling, sibling_site = environment(project, "other")
    (site / "cross.pth").write_text(os.path.relpath(sibling_site, site) + "\n")
    target = donor.parent / "new" if clone else donor
    with pytest.raises(ValueError, match="Unapproved import path"):
        isolation.build_environment_plan(project, target, donor if clone else None)
    assert (site / "cross.pth").is_file()
    assert not (project / ".local-data/runtime-isolation-backups").exists()


def test_noop_checks_editable_sibling_references(project):
    target, site = environment(project, "target")
    _, other_site = environment(project, "other")
    (site / "__editable___bad_finder.py").write_text(f"MAPPING = {{'package': '{other_site}/package'}}\n")
    with pytest.raises(ValueError, match="sibling environment"):
        isolation.build_environment_plan(project, target)


def test_relative_fixed_source_pth_is_allowed_but_link_to_sibling_is_not(project):
    target, site = environment(project, "target")
    _, other_site = environment(project, "other")
    source = project / ".runtimes/sources/fixed-source"
    source.mkdir(parents=True)
    hook = site / "source.pth"
    hook.write_text(os.path.relpath(source, site) + "\n")
    assert isolation.build_environment_plan(project, target)["changed"] is False
    source.rmdir()
    source.symlink_to(other_site)
    with pytest.raises(ValueError, match="Unapproved import path"):
        isolation.build_environment_plan(project, target)


def test_unreadable_same_user_process_is_unknown_not_idle(project, tmp_path, monkeypatch):
    from scripts.dev import compact_uv_cache
    donor, _ = environment(project, "base")
    target = donor.parent / "new"
    plan = isolation.build_environment_plan(project, target, donor)
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1/comm").write_text("systemd\n")
    process = proc / "424242"
    (process / "fd").mkdir(parents=True)
    (process / "stat").write_text("424242 (worker) " + " ".join(["S", "1", *(["0"] * 17), "1234"]))
    (process / "cmdline").write_bytes(b"worker\0")
    original = Path.read_text
    def denied(path, *args, **kwargs):
        if path == process / "maps":
            raise PermissionError("live same-user process maps inaccessible")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", denied)
    monkeypatch.setattr(isolation, "process_references", lambda paths: compact_uv_cache.process_references(paths, proc=proc))
    with pytest.raises(ValueError, match="unaudited processes"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "blocked.jsonl")
    assert not target.exists()
    assert not (tmp_path / "blocked.jsonl").exists()


def test_isolated_process_inventory_cannot_authorize_environment_copy(project, tmp_path, monkeypatch):
    donor, _ = environment(project, "base")
    plan = isolation.build_environment_plan(project, donor.parent / "new", donor)
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report(host_init_visible=False))
    with pytest.raises(ValueError, match="Host process inventory unavailable"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "blocked.jsonl")


def test_process_exemption_is_identity_bound_recorded_and_cannot_hide_reference(project, tmp_path, monkeypatch):
    donor, _ = environment(project, "base")
    plan = isolation.build_environment_plan(project, donor.parent / "new", donor)
    identity = {"pid": 424242, "uid": os.geteuid(), "starttime_ticks": 123,
                "boot_id": "boot", "comm": "session-helper", "cmdline": [],
                "cmdline_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}
    path = tmp_path / "exemptions.json"
    path.write_text(json.dumps({"schema_version": "uv-cache-process-exemptions.v1",
                               "entries": [{"identity": identity, "reason": "Audited unrelated session helper"}]}))
    with pytest.raises(ValueError, match="reviewed SHA"):
        isolation.load_exemptions(path, "wrong")
    exemptions = isolation.load_exemptions(path, isolation._sha(path))
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report(inaccessible_same_user_pids=[424242]))
    monkeypatch.setattr(isolation, "process_identity", lambda pid: {**identity, "starttime_ticks": 456})
    with pytest.raises(ValueError, match="identity changed"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "changed.jsonl", exemptions=exemptions)
    monkeypatch.setattr(isolation, "process_identity", lambda pid: identity)
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report(referencing_pids=[424242]))
    with pytest.raises(ValueError, match="Stop referencing"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "reference.jsonl", exemptions=exemptions)
    monkeypatch.setattr(isolation, "_active_references", lambda paths: idle_report(inaccessible_same_user_pids=[424242]))
    journal = tmp_path / "allowed.jsonl"
    isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), journal, exemptions=exemptions)
    records = [json.loads(line) for line in journal.read_text().splitlines()]
    for row in (records[0], next(r for r in records if r['event'] == 'replace_intent')):
        assert row['process_check']['applied_process_exemptions'][0]['identity'] == identity
        assert row['process_check']['process_exemptions_sha256'] == isolation._sha(path)


def test_process_becoming_unknown_before_swap_keeps_original(project, tmp_path, monkeypatch):
    donor, donor_site = environment(project, "base")
    target, site = environment(project, "target")
    (site / "parent.pth").write_text(str(donor_site))
    plan = isolation.build_environment_plan(project, target)
    checks = iter([idle_report(), idle_report(inaccessible_same_user_pids=[424242])])
    monkeypatch.setattr(isolation, "_active_references", lambda paths: next(checks))
    with pytest.raises(ValueError, match="unaudited processes"):
        isolation.execute_environment_plan(plan, isolation.plan_sha256(plan), tmp_path / "guard.jsonl")
    assert (site / "parent.pth").exists()
    assert not (project / ".local-data/runtime-isolation-backups").exists()
