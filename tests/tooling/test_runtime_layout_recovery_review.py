"""Failure-injection checks added during the independent relocation review."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("runtime_layout_review", Path(__file__).resolve().parents[2] / "scripts/dev/organize_runtime_layout.py")
layout = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(layout)


def project(root):
    root.mkdir()
    (root / ".sim-platform-root").touch()
    for name in ("libero", "maniskill"):
        env = root / ".runtimes" / name
        (env / "bin").mkdir(parents=True)
        (env / "bin/entry").write_text(f"#!{env}/bin/python\nprint('entry')\n")
        (env / "lib").mkdir()
    return root


def test_rollback_resumes_after_one_environment_has_moved_back(tmp_path, monkeypatch):
    root = project(tmp_path / "project")
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    original_rename = Path.rename
    def interrupt_after_maniskill(path, target):
        if path == root / ".runtimes/envs/libero":
            raise OSError("simulated interruption after a prior env was restored")
        return original_rename(path, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt_after_maniskill)
        with pytest.raises(OSError, match="simulated interruption"):
            layout.rollback(journal)
    assert (root / ".runtimes/maniskill").is_dir()
    assert layout.rollback(journal)["status"] == "rolled_back"
    for name in ("libero", "maniskill"):
        env = root / ".runtimes" / name
        assert (env / "bin/entry").read_text().startswith(f"#!{env}/bin/python")


def test_journal_inside_moving_environment_rejected_before_any_write(tmp_path):
    root = project(tmp_path / "project")
    journal = root / ".runtimes/libero/lib/layout-journal"
    plan = layout.build_plan(root)
    with pytest.raises(ValueError, match="[Jj]ournal"):
        layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    assert not journal.exists()
    assert (root / ".runtimes/libero").is_dir()
    assert not (root / ".runtimes/envs/libero").exists()


def linked_project(root):
    root = project(root)
    base = root / ".runtimes/python/base"
    base.parent.mkdir()
    base.write_text("shared base")
    (root / ".runtimes/libero/bin/base").symlink_to("../../python/base")
    return root


def test_journal_link_resolving_inside_moving_environment_is_rejected(tmp_path):
    root = project(tmp_path / "project")
    alias = tmp_path / "journal-parent"
    alias.symlink_to(root / ".runtimes/libero/lib")
    plan = layout.build_plan(root)
    with pytest.raises(ValueError, match="[Jj]ournal"):
        layout.apply(plan, alias / "new-journal", layout.sha(layout.json_bytes(plan)))
    assert not (alias / "new-journal").exists()


def test_rollback_resumes_after_creating_its_staging_link(tmp_path, monkeypatch):
    root = linked_project(tmp_path / "project")
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    original_replace = Path.replace
    def interrupt_link(path, target):
        if path.name.endswith(".runtime-layout-rollback"):
            raise OSError("interrupt rollback staging")
        return original_replace(path, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_link)
        with pytest.raises(OSError, match="interrupt rollback staging"):
            layout.rollback(journal)
    assert layout.rollback(journal)["status"] == "rolled_back"
    assert (root / ".runtimes/libero/bin/base").resolve().is_file()
    assert not list(root.rglob("*.runtime-layout-rollback"))


def test_rollback_recovers_owned_incomplete_apply_link(tmp_path, monkeypatch):
    root = linked_project(tmp_path / "project")
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    original_replace = Path.replace
    def interrupt_link(path, target):
        if path.name.endswith(".runtime-layout-new"):
            raise OSError("interrupt apply staging")
        return original_replace(path, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_link)
        with pytest.raises(OSError, match="interrupt apply staging"):
            layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    assert layout.rollback(journal)["status"] == "rolled_back"
    assert (root / ".runtimes/libero/bin/base").resolve().is_file()
    assert not list(root.rglob("*.runtime-layout-new"))


def test_resumed_rollback_does_not_overwrite_new_changes_at_old_location(tmp_path, monkeypatch):
    root = project(tmp_path / "project")
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    original_rename = Path.rename
    def interrupt_after_maniskill(path, target):
        if path == root / ".runtimes/envs/libero":
            raise OSError("interrupted")
        return original_rename(path, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt_after_maniskill)
        with pytest.raises(OSError):
            layout.rollback(journal)
    modified = root / ".runtimes/maniskill/bin/entry"
    modified.write_text("new user change")
    with pytest.raises(ValueError, match="changed installation"):
        layout.rollback(journal)
    assert modified.read_text() == "new user change"
    assert (root / ".runtimes/envs/libero").is_dir()


def test_completed_migration_does_not_claim_later_staging_name(tmp_path):
    root = linked_project(tmp_path / "project")
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    link = plan["links"][0]
    path = Path(link["destination"])
    foreign = path.with_name(path.name + ".runtime-layout-new")
    foreign.symlink_to(link["after"])
    with pytest.raises(ValueError, match="Unowned or changed"):
        layout.rollback(journal)
    assert foreign.is_symlink()
    assert (root / ".runtimes/envs/libero").is_dir()


def test_generation_install_marker_paths_move_and_rollback_without_history_edit(tmp_path):
    import json
    root = project(tmp_path / "project")
    env = root / ".runtimes/libero"
    marker = {"python": str(env / "bin/python"), "independent_runtime": True,
              "wheel_sha256": "a" * 64}
    (env / "generation-runtime.json").write_text(json.dumps(marker))
    (env / "historical-report.json").write_text(json.dumps(marker))
    (env / "logs").mkdir()
    (env / "logs/generation-runtime.json").write_text(json.dumps(marker))
    plan = layout.build_plan(root)
    journal = tmp_path / "journal"
    layout.apply(plan, journal, layout.sha(layout.json_bytes(plan)))
    new = root / ".runtimes/envs/libero"
    actual = json.loads((new / "generation-runtime.json").read_text())
    assert actual == {**marker, "python": str(new / "bin/python")}
    assert json.loads((new / "historical-report.json").read_text()) == marker
    assert json.loads((new / "logs/generation-runtime.json").read_text()) == marker
    layout.rollback(journal)
    assert json.loads((env / "generation-runtime.json").read_text()) == marker
