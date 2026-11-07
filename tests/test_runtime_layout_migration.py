"""Filesystem safety and reversibility of runtime installation relocation."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/dev/organize_runtime_layout.py"
spec = importlib.util.spec_from_file_location("runtime_layout_migration", SCRIPT)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project with spaces"
    root.mkdir()
    (root / ".sim-platform-root").touch()
    base = root / ".runtimes/python/base/bin"
    base.mkdir(parents=True)
    (base / "python").write_text("base interpreter")
    env = root / ".runtimes/libero"
    (env / "bin").mkdir(parents=True)
    (env / "bin/python").symlink_to("../../python/base/bin/python")
    (env / "bin/entry").write_text(f"#!{env}/bin/python\nprint('entry')\n")
    site = env / "lib/python3.10/site-packages"
    site.mkdir(parents=True)
    source = root / ".runtimes/libero-source"
    source.mkdir()
    (source / "fixed.py").write_text("official = True\n")
    (site / "editable.pth").write_text(str(source) + "\n")
    (env / "pyvenv.cfg").write_text(f"home = {base}\ninclude-system-site-packages = false\n")
    data = root / ".local-data"
    data.mkdir()
    (data / "settings.json").write_text(json.dumps({"python": str(env / "bin/python")}))
    (data / "historical.json").write_text(json.dumps({"python": str(env / "bin/python")}))
    return root


def test_move_preserves_source_bytes_and_repairs_relative_links(project, tmp_path):
    plan = migration.build_plan(project)
    journal = tmp_path / "journal"
    historical = (project / ".local-data/historical.json").read_bytes()
    original = (project / ".runtimes/libero-source/fixed.py").read_bytes()
    state = migration.apply(plan, journal, migration.sha(migration.json_bytes(plan)))
    assert state["status"] == "relocated_requires_validation"
    env = project / ".runtimes/envs/libero"
    assert (env / "bin/python").resolve().is_file()
    assert (env / "bin/entry").read_text().startswith(f"#!{env}/bin/python")
    assert (env / "lib/python3.10/site-packages/editable.pth").read_text() == str(project / ".runtimes/sources/libero-source") + "\n"
    assert (project / ".runtimes/sources/libero-source/fixed.py").read_bytes() == original
    assert (project / ".local-data/historical.json").read_bytes() == historical
    assert migration.build_plan(project)["moves"] == []
    migration.rollback(journal)
    assert (project / ".runtimes/libero/bin/python").resolve().is_file()
    assert (project / ".runtimes/libero/bin/entry").read_text().startswith(f"#!{project}/.runtimes/libero/bin/python")
    assert migration.rollback(journal)["status"] == "rolled_back"


def test_stale_file_blocks_before_any_move(project, tmp_path):
    plan = migration.build_plan(project)
    (project / ".runtimes/libero/bin/entry").write_text("changed after preview")
    with pytest.raises(ValueError, match="changed since preview"):
        migration.apply(plan, tmp_path / "journal", migration.sha(migration.json_bytes(plan)))
    assert (project / ".runtimes/libero").is_dir()
    assert not (project / ".runtimes/envs").exists()


def test_destination_link_or_collision_rejected(project, tmp_path):
    (project / ".runtimes/envs").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="Linked destination"):
        migration.build_plan(project)


def test_alias_must_be_resolved_by_explicit_isolation(project):
    (project / ".runtimes/generation-robocasa").symlink_to("libero")
    with pytest.raises(ValueError, match="alias"):
        migration.build_plan(project)


def test_rollback_refuses_post_migration_user_changes(project, tmp_path):
    plan = migration.build_plan(project)
    journal = tmp_path / "journal"
    migration.apply(plan, journal, migration.sha(migration.json_bytes(plan)))
    settings = project / ".local-data/settings.json"
    settings.write_text('{"user_change": true}')
    with pytest.raises(ValueError, match="changed installation"):
        migration.rollback(journal)
    assert json.loads(settings.read_text())["user_change"] is True


def test_replacement_does_not_confuse_prefix_names():
    replacements = {"/x/.runtimes/libero": "/x/.runtimes/envs/libero"}
    data = b"/x/.runtimes/libero/bin/python /x/.runtimes/libero-source /x/.runtimes/libero_extra"
    assert migration.replace_text(data, replacements) == b"/x/.runtimes/envs/libero/bin/python /x/.runtimes/libero-source /x/.runtimes/libero_extra"
