import importlib.util
from pathlib import Path
import shutil

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "config/runtime-specs/robocasa/link_assets.py"
SPEC = importlib.util.spec_from_file_location("robocasa_asset_localization", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
link_assets = MODULE.link_assets


def asset(root, relative="objects/cup/model.xml", content=b"<mujoco>cup</mujoco>"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_copies_assets_and_survives_removing_source(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    original = asset(source)
    asset(source, "arenas/pinned.xml", b"source-only arena")
    result = link_assets(source, destination)
    target = destination / original.relative_to(source)
    assert result["copied"] == 1
    assert target.read_bytes() == original.read_bytes()
    assert target.stat().st_ino != original.stat().st_ino
    assert not (destination / "arenas/pinned.xml").exists()
    shutil.rmtree(source)
    assert target.read_bytes() == b"<mujoco>cup</mujoco>"


def test_materializes_legacy_link_and_is_idempotent(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    original = asset(source)
    target = destination / original.relative_to(source)
    target.parent.mkdir(parents=True)
    target.symlink_to(original)
    assert link_assets(source, destination)["materialized"] == 1
    assert not target.is_symlink()
    assert target.stat().st_ino != original.stat().st_ino
    before = target.stat()
    assert link_assets(source, destination)["unchanged"] == 1
    assert target.stat().st_ino == before.st_ino
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    shutil.rmtree(source)
    assert target.read_bytes() == b"<mujoco>cup</mujoco>"


def test_preflight_conflict_leaves_all_destinations_unchanged(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    asset(source, "objects/a.xml", b"new")
    asset(source, "objects/z.xml", b"conflicting source")
    existing = asset(destination, "objects/z.xml", b"preserved destination")
    with pytest.raises(ValueError, match="Conflicting asset file"):
        link_assets(source, destination)
    assert existing.read_bytes() == b"preserved destination"
    assert not (destination / "objects/a.xml").exists()


@pytest.mark.parametrize("side", ["source", "destination"])
def test_rejects_directory_symlink_escape(tmp_path, side):
    source, destination, outside = tmp_path / "source", tmp_path / "destination", tmp_path / "outside"
    asset(source)
    outside.mkdir()
    if side == "source":
        (source / "fixtures").symlink_to(outside, target_is_directory=True)
    else:
        destination.mkdir()
        (destination / "objects").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="directory.*link|symlink directory"):
        link_assets(source, destination)
    assert list(outside.iterdir()) == []


def test_rejects_source_file_link_escape(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    outside = asset(tmp_path / "outside")
    (source / "objects").mkdir(parents=True)
    (source / "objects/model.xml").symlink_to(outside)
    with pytest.raises(ValueError, match="Source asset escapes"):
        link_assets(source, destination)
    assert not destination.exists()


def test_rejects_conflicting_target_link_even_when_bytes_match(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    original = asset(source)
    outside = asset(tmp_path / "other")
    target = destination / original.relative_to(source)
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="Conflicting asset link"):
        link_assets(source, destination)
    assert target.is_symlink()
    assert outside.read_bytes() == original.read_bytes()


def test_rejects_uncovered_external_links_before_copying(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    asset(source)
    outside = asset(tmp_path / "outside")
    destination.mkdir()
    (destination / "uncovered.xml").symlink_to(outside)
    with pytest.raises(ValueError, match="Uncovered external asset link"):
        link_assets(source, destination)
    assert not (destination / "objects").exists()


def test_dry_run_does_not_create_destination(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    asset(source)
    result = link_assets(source, destination, dry_run=True)
    assert result["copied"] == 1
    assert result["dry_run"] is True
    assert not destination.exists()


def test_rejects_destination_root_symlink(tmp_path):
    source, destination, outside = tmp_path / "source", tmp_path / "destination", tmp_path / "outside"
    asset(source)
    outside.mkdir()
    destination.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink directory"):
        link_assets(source, destination)
    assert list(outside.iterdir()) == []


def test_failed_copy_preserves_original_link_and_removes_temporary_file(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "destination"
    original = asset(source)
    target = destination / original.relative_to(source)
    target.parent.mkdir(parents=True)
    target.symlink_to(original)

    def fail_copy(input_stream, output, *, length):
        output.write(b"incomplete")
        raise OSError("simulated interrupted copy")

    monkeypatch.setattr(MODULE.shutil, "copyfileobj", fail_copy)
    with pytest.raises(OSError, match="interrupted copy"):
        link_assets(source, destination)
    assert target.is_symlink()
    assert list(target.parent.iterdir()) == [target]
    assert original.read_bytes() == b"<mujoco>cup</mujoco>"


@pytest.mark.parametrize("nested", ["source", "destination"])
def test_rejects_overlapping_roots(tmp_path, nested):
    root = tmp_path / "assets"
    asset(root)
    child = root / "objects"
    source, destination = (child, root) if nested == "source" else (root, child)
    with pytest.raises(ValueError, match="non-overlapping"):
        link_assets(source, destination)
