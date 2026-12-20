"""Only a durable vault may leave a newly captured source frozen."""

from contextlib import closing
import errno
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from local_platform.migration import snapshot
from local_platform.persistence import freeze


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.delenv("SIM_PLATFORM_DOMAIN_BACKEND", raising=False)
    root = tmp_path / "source"
    root.mkdir()
    with closing(sqlite3.connect(root / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=7")
    recording = root / "runs/old/result"
    recording.parent.mkdir(parents=True)
    recording.write_bytes(b"recording")
    return root


def writable(source):
    assert not os.path.lexists(source / freeze.MARKER)
    with freeze.claim_application_root(source):
        with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (7,)


@pytest.mark.parametrize("invalid", ["occupied", "symlink", "file", "other-snapshot", "busy"])
def test_unusable_destination_never_freezes_source(source, tmp_path, invalid):
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    if invalid == "occupied":
        (vault / "databases").mkdir()
        (vault / "databases/runs.sqlite3").write_bytes(b"private backup")
    elif invalid == "symlink":
        vault.rename(tmp_path / "original")
        vault.symlink_to(tmp_path / "original")
    elif invalid == "file":
        vault = vault / "existing"
        vault.write_bytes(b"private backup")
    elif invalid == "other-snapshot":
        second = tmp_path / "second"
        second.mkdir()
        with closing(sqlite3.connect(second / "platform.sqlite3")) as db:
            db.execute("PRAGMA user_version=3")
        snapshot.capture(second, vault)
    before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
    fd = os.open(tmp_path if invalid == "file" else vault, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if invalid == "busy":
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises((ValueError, OSError)):
            snapshot.capture(source, vault)
    finally:
        os.close(fd)
    writable(source)
    assert before == {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}


@pytest.mark.parametrize("stage", ["database_snapshot", "inventory", "write_document"])
def test_failed_copy_releases_exclusive_lock_and_allows_safe_retry(source, tmp_path, monkeypatch, stage):
    vault = tmp_path / "vault"

    def fail(*args):
        with pytest.raises(BlockingIOError):
            freeze.claim_application_root(source)
        raise OSError(errno.ENOSPC, "test scratch full")

    with monkeypatch.context() as patch:
        patch.setattr(snapshot, stage, fail)
        with pytest.raises(OSError, match="scratch full"):
            snapshot.capture(source, vault)
    writable(source)
    assert not (vault / "snapshot.json").exists()
    seal = snapshot.capture(source, vault)
    snapshot.verify_snapshot(vault, seal)
    assert seal == snapshot.capture(source, vault)
    assert json.loads((source / freeze.MARKER).read_bytes())["source_id"] == seal["source_id"]
    with pytest.raises(RuntimeError, match="frozen"):
        freeze.claim_application_root(source)


def test_lost_marker_publication_never_adopts_the_stale_vault(source, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    link = os.link

    def fail(src, dst, **kwargs):
        if dst == source / freeze.MARKER:
            snapshot.verify_snapshot(vault, snapshot.read_manifest(vault))
            with pytest.raises(BlockingIOError):
                freeze.claim_application_root(source)
            raise OSError(errno.EIO, "test interrupted")
        link(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(OSError, match="test interrupted"):
            snapshot.capture(source, vault)
    writable(source)
    orphan = snapshot.read_manifest(vault)
    (source / "runs/old/result").write_bytes(b"new bytes")
    with pytest.raises(ValueError):
        snapshot.capture(source, vault)
    writable(source)
    fresh = snapshot.capture(source, tmp_path / "fresh")
    assert orphan["source_id"] != fresh["source_id"]
    assert orphan["files"] != fresh["files"]
    snapshot.verify_snapshot(vault, orphan)


def test_process_exit_during_copy_leaves_source_open_and_keeps_partial_vault(source, tmp_path):
    vault = tmp_path / "interrupted"
    script = """
import os, sys
from local_platform.migration import snapshot
snapshot.inventory = lambda *_: os._exit(76)
snapshot.capture(sys.argv[1], sys.argv[2])
"""
    result = subprocess.run([sys.executable, "-B", "-c", script, source, vault], timeout=30)
    assert result.returncode == 76
    writable(source)
    partial, = vault.glob(".capture-*/databases/runs.sqlite3")
    before = partial.read_bytes()
    with pytest.raises(ValueError, match="empty migration vault"):
        snapshot.capture(source, vault)
    writable(source)
    manifest = snapshot.capture(source, tmp_path / "retry")
    snapshot.verify_snapshot(tmp_path / "retry", manifest)
    assert partial.read_bytes() == before


@pytest.mark.parametrize("state", ["unbound", "selected", "legacy", "wrong-authority"])
def test_precapture_marker_never_gets_replaced_or_reassigned(source, tmp_path, state):
    marker = source / freeze.MARKER
    value = {"schema": freeze.FROZEN_SCHEMA, "source_id": str(uuid4())}
    if state == "selected":
        value["target"] = {"file_id": str(uuid4()), "instance_id": str(uuid4()), "snapshot_sha256": "c" * 64}
    elif state == "legacy":
        value["schema"] = "sim-platform-frozen-source.v1"
    elif state == "wrong-authority":
        (source / "database-authority.json").write_text("{}")
    marker.write_text(json.dumps(value))
    before = marker.read_bytes()
    if state == "unbound":
        assert snapshot.capture(source, tmp_path / "vault")["source_id"] == value["source_id"]
    else:
        with pytest.raises(ValueError):
            snapshot.capture(source, tmp_path / "vault")
    assert marker.read_bytes() == before


def test_capture_preserves_preexisting_marker_on_read_error(source, tmp_path):
    vault = tmp_path / "vault"
    snapshot.capture(source, vault)
    marker = (source / freeze.MARKER).read_bytes()
    (vault / "databases/runs.sqlite3").write_bytes(b"truncated")
    with pytest.raises(ValueError, match="snapshot bytes changed"):
        snapshot.capture(source, vault)
    assert (source / freeze.MARKER).read_bytes() == marker
