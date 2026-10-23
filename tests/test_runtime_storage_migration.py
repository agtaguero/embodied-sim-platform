"""Exercise storage migration against real temporary files, never local runtimes."""
import importlib.util
import os
from pathlib import Path
import stat

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "runtime_storage_migration", ROOT / "scripts/dev/migrate_runtime_storage.py")
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".sim-platform-root").write_text("test project\n")
    return root


def write_file(root, name, content=b"preserved bytes\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def snapshot(root):
    """Detect changes to contents, links, file identity and directory entries."""
    result = {}
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(parent) / name
            info = path.lstat()
            content = (os.readlink(path) if stat.S_ISLNK(info.st_mode)
                       else path.read_bytes() if stat.S_ISREG(info.st_mode) else None)
            result[str(path.relative_to(root))] = (
                info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_nlink, content)
    return result


def test_preview_is_read_only_and_apply_preserves_files_and_hardlinks(project):
    cases = [
        (".cache/groot17-wheelhouse/torch.whl", ".cache/wheels/groot17/torch.whl"),
        (".runtimes/isaaclab-assets/scene.usda", ".runtimes/assets/isaaclab/scene.usda"),
        (".cache/maniskill/data/robots/robot.urdf", ".runtimes/assets/maniskill/data/robots/robot.urdf"),
        (".cache/maniskill/physx/version/library.so", ".runtimes/assets/maniskill/physx/version/library.so"),
        (".cache/maniskill/downloads/archive.zip", ".cache/downloads/maniskill/archive.zip"),
        (".cache/maniskill/unitree_h1_metadata/.git/config", ".cache/downloads/maniskill/metadata/.git/config"),
    ]
    for index, (old, _) in enumerate(cases):
        path = write_file(project, old, bytes([index]) * (index + 5))
        path.chmod(0o640)
    wheel = project / cases[0][0]
    installed = project / ".runtimes/policy-groot17/lib/installed.bin"
    installed.parent.mkdir(parents=True)
    os.link(wheel, installed)
    write_file(project, ".cache/uv/archive-v0/keep", b"build cache stays here")
    before = snapshot(project)

    preview = migration.migrate(project)
    assert preview["applied"] is False
    assert preview["pending_moves"] == len(cases)
    assert snapshot(project) == before

    result = migration.migrate(project, apply=True)
    after = snapshot(project)
    assert result["regular_files_unchanged"] is True
    for old, new in cases:
        assert not (project / old).exists()
        assert after[new] == before[old]
    assert after[str(installed.relative_to(project))] == before[str(installed.relative_to(project))]
    assert os.path.samefile(project / cases[0][1], installed)
    assert installed.stat().st_nlink == 2
    assert after[".cache/uv/archive-v0/keep"] == before[".cache/uv/archive-v0/keep"]


def test_wheel_links_keep_original_targets_and_second_apply_changes_nothing(project):
    wheel_links = []
    for index in range(50):
        family = "robotwin" if index % 2 == 0 else "simpler"
        filename = f"package_{index}.whl"
        original = write_file(project, f".runtimes/{family}-wheels/{filename}", str(index).encode())
        link = project / ".runtimes/robotwin-verified-wheels" / filename
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(original)
        wheel_links.append((filename, family, original.stat().st_ino, original.read_bytes()))

    first = migration.migrate(project, apply=True)
    assert first["retargeted_links"] == 50
    for filename, family, inode, content in wheel_links:
        link = project / ".cache/wheels/robotwin-verified" / filename
        target = project / f".cache/wheels/{family}" / filename
        assert link.is_symlink()
        assert not Path(os.readlink(link)).is_absolute()
        assert link.resolve() == target
        assert link.stat().st_ino == inode
        assert link.read_bytes() == content
    before_repeat = snapshot(project)

    second = migration.migrate(project, apply=True)
    assert second["pending_moves"] == 0
    assert second["retargeted_links"] == 0
    assert snapshot(project) == before_repeat


@pytest.mark.parametrize("verified_directory_already_moved", [False, True])
def test_interrupted_migration_repairs_old_absolute_wheel_links(
    project, verified_directory_already_moved,
):
    wheel_links = []
    for index in range(50):
        family = "robotwin" if index % 2 == 0 else "simpler"
        filename = f"package_{index}.whl"
        wheel = write_file(project, f".runtimes/{family}-wheels/{filename}", str(index).encode())
        link = project / ".runtimes/robotwin-verified-wheels" / filename
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(wheel)
        wheel_links.append((filename, family, wheel.stat().st_ino, wheel.read_bytes()))

    # Simulate interruption after wheel directories were renamed, either
    # before or after the verified directory moved, but before links changed.
    destination = project / ".cache/wheels"
    destination.mkdir(parents=True)
    for family in ("robotwin", "simpler"):
        (project / f".runtimes/{family}-wheels").rename(destination / family)
    if verified_directory_already_moved:
        (project / ".runtimes/robotwin-verified-wheels").rename(destination / "robotwin-verified")
    interrupted_links = (destination / "robotwin-verified" if verified_directory_already_moved
                         else project / ".runtimes/robotwin-verified-wheels")
    assert all(path.is_symlink() and not path.exists() for path in interrupted_links.iterdir())

    result = migration.migrate(project, apply=True)
    assert result["pending_moves"] == (0 if verified_directory_already_moved else 1)
    assert result["retargeted_links"] == 50
    for filename, family, inode, content in wheel_links:
        link = destination / "robotwin-verified" / filename
        assert link.is_symlink()
        assert not Path(os.readlink(link)).is_absolute()
        assert link.resolve() == destination / family / filename
        assert link.stat().st_ino == inode
        assert link.read_bytes() == content
    before_repeat = snapshot(project)

    repeated = migration.migrate(project, apply=True)
    assert repeated["pending_moves"] == 0
    assert repeated["retargeted_links"] == 0
    assert snapshot(project) == before_repeat


def test_existing_destination_refuses_all_moves_before_modifying_any_file(project):
    write_file(project, ".cache/groot17-wheelhouse/first.whl")
    write_file(project, ".runtimes/robotwin-wheels/existing.whl", b"old")
    write_file(project, ".cache/wheels/robotwin/existing.whl", b"new")
    before = snapshot(project)

    with pytest.raises(ValueError, match="Both paths exist"):
        migration.migrate(project, apply=True)
    assert snapshot(project) == before


@pytest.mark.parametrize("linked_parent", ["source", "destination"])
def test_symlinked_parent_is_rejected_without_changes(project, tmp_path, linked_parent):
    write_file(project, ".cache/groot17-wheelhouse/first.whl")
    external = tmp_path / "outside"
    external.mkdir()
    if linked_parent == "source":
        write_file(external, "robotwin-wheels/target.whl")
        (project / ".runtimes").symlink_to(external, target_is_directory=True)
    else:
        (project / ".cache/wheels").symlink_to(external, target_is_directory=True)
    before = snapshot(project)
    external_before = snapshot(external)

    with pytest.raises(ValueError, match="symlink"):
        migration.migrate(project, apply=True)
    assert snapshot(project) == before
    assert snapshot(external) == external_before


def test_nested_metadata_collision_is_rejected_before_any_move(project):
    write_file(project, ".cache/groot17-wheelhouse/first.whl")
    write_file(project, ".cache/maniskill/downloads/metadata/keep.json", b"existing metadata")
    write_file(project, ".cache/maniskill/unitree_h1_metadata/keep.json", b"different metadata")
    before = snapshot(project)

    with pytest.raises(ValueError, match="Nested destination already exists"):
        migration.migrate(project, apply=True)
    assert snapshot(project) == before


def test_file_in_destination_parent_chain_is_rejected_before_any_move(project):
    write_file(project, ".cache/groot17-wheelhouse/first.whl")
    write_file(project, ".runtimes/simpler-package-args.txt")
    write_file(project, ".local-data/logs", b"this is a file, not a log directory")
    before = snapshot(project)

    with pytest.raises(ValueError):
        migration.migrate(project, apply=True)
    assert snapshot(project) == before
