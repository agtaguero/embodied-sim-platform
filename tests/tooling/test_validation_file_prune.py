import importlib.util
import os
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "prune_validation_files", Path(__file__).parents[2] / "scripts/dev/prune_validation_files.py")
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)


def plan_for(tmp_path):
    root = tmp_path / "validation"
    root.mkdir()
    source = root / "scratch.npz"
    retained = root / "published.npz"
    source.write_bytes(b"saved trajectory")
    retained.write_bytes(source.read_bytes())
    plan = {"schema_version": "validation-file-prune.v1", "root": str(root),
            "protected": ["active"], "files": [
                {"path": source.name, "fingerprint": prune.fingerprint(source),
                 "kind": "duplicate", "retain": str(retained),
                 "reason": "Verified published copy retained after completed audit"}]}
    return plan, source, retained


def test_preview_then_exact_file_delete_preserves_metadata_and_published(tmp_path):
    plan, source, retained = plan_for(tmp_path)
    metadata = source.parent / "manifest.json"
    metadata.write_text('{"status":"READY"}')
    prune.validate_plan(plan)
    assert source.exists()
    assert prune.execute(plan, tmp_path / "journal.jsonl") == 1
    assert not source.exists()
    assert retained.read_bytes() == b"saved trajectory"
    assert metadata.read_text() == '{"status":"READY"}'
    assert '"event": "completed"' in (tmp_path / "journal.jsonl").read_text()


@pytest.mark.parametrize("name", ["../escape.npz", "/tmp/escape.npz", "active/../scratch.npz", "./scratch.npz"])
def test_path_escape_rejected(tmp_path, name):
    plan, source, _ = plan_for(tmp_path)
    plan["files"][0]["path"] = name
    with pytest.raises(ValueError):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()
    assert not (tmp_path / "journal").exists()


@pytest.mark.parametrize("target", ["root", "parent", "source", "retained"])
def test_symlink_not_followed(tmp_path, target):
    plan, source, retained = plan_for(tmp_path)
    if target == "root":
        link = tmp_path / "alias"
        link.symlink_to(source.parent, target_is_directory=True)
        plan["root"] = str(link)
    elif target == "parent":
        link = source.parent / "alias"
        link.symlink_to(source.parent, target_is_directory=True)
        plan["files"][0]["path"] = "alias/scratch.npz"
    elif target == "source":
        source.unlink()
        source.symlink_to(retained)
    else:
        retained.unlink()
        retained.symlink_to(source)
    with pytest.raises(OSError):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()


def test_stale_second_candidate_prevents_any_deletion(tmp_path):
    plan, source, _ = plan_for(tmp_path)
    second = source.parent / "second.npz"
    second.write_bytes(b"obsolete")
    plan["files"].append({"path": second.name, "fingerprint": prune.fingerprint(second),
                          "kind": "obsolete", "reason": "Superseded; original source retained"})
    second.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Stale"):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()
    assert second.exists()


def test_changed_retained_copy_prevents_delete(tmp_path):
    plan, source, retained = plan_for(tmp_path)
    retained.write_bytes(b"not identical")
    with pytest.raises(ValueError, match="Retained copy differs"):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()


def test_retained_copy_cannot_be_in_same_plan(tmp_path):
    plan, source, retained = plan_for(tmp_path)
    plan["files"].append({"path": retained.name, "fingerprint": prune.fingerprint(retained),
                          "kind": "obsolete", "reason": "Would remove last copy"})
    with pytest.raises(ValueError, match="also scheduled"):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists() and retained.exists()


def test_active_subtree_is_protected(tmp_path):
    plan, source, _ = plan_for(tmp_path)
    active = source.parent / "active"
    active.mkdir()
    moved = active / source.name
    source.rename(moved)
    plan["files"][0].update(path="active/scratch.npz", fingerprint=prune.fingerprint(moved))
    with pytest.raises(ValueError, match="protected"):
        prune.execute(plan, tmp_path / "journal")
    assert moved.exists()


def test_existing_journal_is_never_overwritten(tmp_path):
    plan, source, _ = plan_for(tmp_path)
    journal = tmp_path / "journal"
    journal.write_text("prior evidence")
    with pytest.raises(FileExistsError):
        prune.execute(plan, journal)
    assert source.exists()
    assert journal.read_text() == "prior evidence"


def test_intent_write_failure_prevents_unlink(tmp_path, monkeypatch):
    plan, source, _ = plan_for(tmp_path)
    original = prune.append_record
    def fail(stream, record):
        if record["event"] == "delete_intent":
            raise OSError("disk full")
        return original(stream, record)
    monkeypatch.setattr(prune, "append_record", fail)
    with pytest.raises(OSError, match="disk full"):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()


def test_unreviewed_or_empty_reason_is_rejected(tmp_path):
    plan, source, _ = plan_for(tmp_path)
    plan["files"][0]["reason"] = ""
    with pytest.raises(ValueError, match="retention decision"):
        prune.execute(plan, tmp_path / "journal")
    assert source.exists()


def test_journal_directory_is_durable_before_first_unlink(tmp_path, monkeypatch):
    plan, source, _ = plan_for(tmp_path)
    expected = tmp_path.stat().st_ino
    synced = set()
    original_sync, original_unlink = os.fsync, os.unlink
    def sync(fd):
        synced.add(os.fstat(fd).st_ino)
        return original_sync(fd)
    def unlink(*args, **kwargs):
        assert expected in synced
        return original_unlink(*args, **kwargs)
    monkeypatch.setattr(prune.os, "fsync", sync)
    monkeypatch.setattr(prune.os, "unlink", unlink)
    assert prune.execute(plan, tmp_path / "journal") == 1
    assert not source.exists()


def test_journal_symlink_parent_rejected_before_delete(tmp_path):
    plan, source, _ = plan_for(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        prune.execute(plan, alias / "journal")
    assert source.exists()
    assert not (tmp_path / "journal").exists()
