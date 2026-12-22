"""Only a durable vault may leave a newly captured source frozen."""

from contextlib import closing
import errno
import fcntl
import json
import os
from pathlib import Path
from shutil import copytree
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


def test_publication_requires_atomic_no_replace_even_when_target_was_absent(tmp_path, monkeypatch):
    from local_platform.migration import files

    source, dest = tmp_path / "temporary", tmp_path / "new"
    source.mkdir()
    with pytest.raises(ValueError, match="path"):
        files.publish_new(source, str(dest) + "\0ignored")
    monkeypatch.setattr(files.ctypes, "CDLL", lambda *_args, **_kw: object())
    with pytest.raises(OSError) as error:
        files.publish_new(source, dest)
    assert error.value.errno == errno.ENOSYS and source.is_dir() and not dest.exists()


@pytest.mark.parametrize("member", ["databases", "objects", "snapshot.json"])
def test_new_snapshot_never_replaces_an_entry_created_during_capture(source, tmp_path, monkeypatch, member):
    vault = tmp_path / "vault"
    destination = vault / member
    verify = snapshot.verify_frozen_state
    prior = []

    def create(*args):
        result = verify(*args)
        if member == "snapshot.json":
            destination.write_bytes(b"other")
        else:
            destination.mkdir()
        prior.append(destination.stat())
        return result

    monkeypatch.setattr(snapshot, "verify_frozen_state", create)
    with pytest.raises(FileExistsError):
        snapshot.capture(source, vault)
    assert os.path.samestat(destination.stat(), prior[0])
    if member == "snapshot.json":
        assert destination.read_bytes() == b"other"
    else:
        assert not list(destination.iterdir()) and not (vault / "snapshot.json").exists()
    writable(source)


def test_hydration_does_not_adopt_a_new_empty_directory(source, tmp_path, monkeypatch):
    from local_platform.migration import materialize

    vault, destination = tmp_path / "vault", tmp_path / "new"
    snapshot.capture(source, vault)
    original = materialize.verify_snapshot
    prior = []

    def create(*args, **kwargs):
        result = original(*args, **kwargs)
        destination.mkdir()
        prior.append(destination.stat())
        return result

    monkeypatch.setattr(materialize, "verify_snapshot", create)
    with pytest.raises(FileExistsError):
        materialize.materialize(vault, destination)
    assert os.path.samestat(destination.stat(), prior[0]) and not list(destination.iterdir())
    assert not list(tmp_path.glob(".migration-files-*"))


def writable(source):
    assert not os.path.lexists(source / freeze.MARKER)
    with freeze.claim_application_root(source):
        with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (7,)


@pytest.mark.parametrize("fault", ["empty", "shared", "new-database", "replacement"])
def test_a_new_freeze_must_have_databases_safe_to_reopen(source, tmp_path, monkeypatch, fault):
    path = source / "models.sqlite3"
    vault = tmp_path / "vault"

    def create():
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE owned (id INTEGER PRIMARY KEY)")

    if fault == "empty":
        path.touch()
    elif fault == "shared":
        create()
        (tmp_path / "linked").hardlink_to(path)
    else:
        if fault == "replacement":
            create()
        original = snapshot.inventory

        def race(root, staging):
            result = original(root, staging)
            if fault == "replacement":
                path.rename(tmp_path / "original")
            create()
            return result

        monkeypatch.setattr(snapshot, "inventory", race)
    with pytest.raises(ValueError, match="SQLite"):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists() and path.is_file()
    writable(source)


def test_generation_record_modified_while_capturing_prevents_publication(source, tmp_path, monkeypatch):
    job = source / "generation/jobs/job.json"
    job.parent.mkdir(parents=True)
    job.write_text('{"status":"failed"}')
    inventory = snapshot.inventory

    def changed(root, vault):
        files = inventory(root, vault)
        job.write_text('{"status":"queued"}')
        return files

    monkeypatch.setattr(snapshot, "inventory", changed)
    vault = tmp_path / "vault"
    with pytest.raises(ValueError):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists()
    writable(source)


@pytest.mark.parametrize("member", [
    "protocol-plans", "composed-evaluations", "external-model-validations", "resources",
    "generation-batches", "generation", "capture/cap-one", "external-session-owners",
])
def test_capture_rejects_another_roots_directory_even_when_children_are_optional(source, tmp_path, member, monkeypatch):
    from local_platform.persistence.domain import DOMAIN_FILES

    vault, other = tmp_path / "vault", tmp_path / "other"
    other.mkdir()
    linked = source / member
    linked.parent.mkdir(exist_ok=True)
    linked.symlink_to(other, target_is_directory=True)
    for name in DOMAIN_FILES.values():
        if name.startswith(member + "/"):
            with closing(sqlite3.connect(other / name.split("/")[-1])) as db:
                db.execute("PRAGMA user_version=8")
    if member == "generation":
        (other / "dataset-pins.json").write_text("{}")
    if member == "capture/cap-one":
        (other / "session.json").write_text('{"status":"saved"}')
    if member == "external-session-owners":
        (other / "closed.json").write_text('{"state":"CLOSED"}')
    before = {p.name: p.read_bytes() for p in other.iterdir()}
    original_read = Path.read_bytes

    def read(path):
        if path.resolve().parent == other:
            pytest.fail("Read a different instance's document before checking its parent")
        return original_read(path)

    with pytest.raises(ValueError), monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read)
        snapshot.capture(source, vault)
    assert {p.name: p.read_bytes() for p in other.iterdir()} == before
    assert not (vault / "snapshot.json").exists()
    writable(source)


@pytest.mark.parametrize("relative", [
    "generation-batches", "protocol-plans", "protocol-plans/plans.sqlite3", "execution-capacity.sqlite3",
    "cluster-attempts.sqlite3", "generation", "generation/dataset-pins.json", "generation/source-families.json",
    "external-session-owners",
    "platform.sqlite3-journal", "platform.sqlite3-wal", "platform.sqlite3-shm",
])
def test_dangling_member_is_not_treated_as_an_absent_optional_source(source, tmp_path, relative):
    vault = tmp_path / "vault"
    member = source / relative
    member.parent.mkdir(exist_ok=True)
    member.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists()
    writable(source)


def test_legacy_ownership_does_not_create_locks_in_another_root(source, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (source / "generation-batches").symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError), freeze.legacy_ownership(source):
        pytest.fail("An external batch controller lock was accepted")
    assert not list(other.iterdir())
    writable(source)


def test_present_non_directory_cannot_hide_an_optional_database(source, tmp_path):
    (source / "protocol-plans").write_text("not a directory")
    with pytest.raises(ValueError):
        snapshot.capture(source, tmp_path / "vault")
    writable(source)


@pytest.mark.parametrize("kind", ["source", "vault-parent", "database-directory", "object-directory"])
def test_capture_and_reverification_reject_linked_roots(source, tmp_path, kind):
    vault, alias = tmp_path / "vault", tmp_path / "alias"
    if kind in {"source", "vault-parent"}:
        alias.symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(ValueError):
            snapshot.capture(alias / source.name if kind == "source" else source,
                             alias / "vault" if kind == "vault-parent" else vault)
        assert not (vault / "snapshot.json").exists()
        writable(source)
    else:
        manifest = snapshot.capture(source, vault)
        directory = vault / ("databases" if kind == "database-directory" else "objects")
        directory.symlink_to(directory.rename(tmp_path / "other"), target_is_directory=True)
        with pytest.raises(ValueError):
            snapshot.verify_snapshot(vault, manifest)
        assert (source / freeze.MARKER).is_file()


@pytest.mark.parametrize("nested", [False, True])
def test_hydration_validates_before_creating_any_directories(source, tmp_path, nested):
    from local_platform.migration.files import hydrate

    vault, root, other = (tmp_path / p for p in ("vault", "root", "other"))
    manifest = snapshot.capture(source, vault)
    other.mkdir()
    if nested:
        root.mkdir()
    (root / "runs" if nested else root).symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError):
        hydrate(vault, root, manifest["files"])
    assert not list(other.iterdir())


def test_staged_snapshot_verification_does_not_create_a_folder_through_a_link(source, tmp_path):
    vault, other, alias = (tmp_path / p for p in ("vault", "other", "alias"))
    manifest = snapshot.capture(source, vault)
    other.mkdir()
    alias.symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError):
        snapshot.verify_snapshot(vault, manifest, stage_artifacts=alias / "stage")
    assert not list(other.iterdir())


def test_relative_cli_paths_preserve_standalone_documents_and_optional_domains(source, tmp_path, monkeypatch, capsys):
    from local_platform.migration import __main__ as cli
    from local_platform.migration.files import walk_sources

    (source / "generation").mkdir()
    (source / "generation/dataset-pins.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    cli.main(["snapshot", "--source", "source", "--vault", "vault"])
    receipt = json.loads(capsys.readouterr().out)
    manifest = snapshot.read_manifest(Path("vault"))
    assert (receipt["source_id"], receipt["snapshot_sha256"]) == (manifest["source_id"], manifest["sha256"])
    assert set(manifest["databases"]) == {"runs"} and not manifest["history"]
    assert {(row["path"], row["kind"]) for row in manifest["files"]} == {
        ("runs/old/result", "artifact"), ("generation/dataset-pins.json", "document"),
    }
    assert all(path.is_relative_to("source") for path, _ in walk_sources(Path("source")))
    cli.main(["hydrate", "--vault", "vault", "--destination", "restored"])
    assert (tmp_path / "restored/runs/old/result").read_bytes() == b"recording"
    assert not (tmp_path / "restored/generation").exists()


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
        if Path(dst).name == freeze.MARKER:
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


@pytest.mark.parametrize("fault", ["root", "lock", "binding", "during-link"])
def test_freeze_cannot_mark_a_different_source_after_vault_publication(source, tmp_path, monkeypatch, fault):
    vault, prior = tmp_path / "vault", tmp_path / "prior"
    publish, link = snapshot._publish_snapshot, os.link

    def exchange():
        source.rename(prior)
        copytree(prior, source)

    def published(*args):
        result = publish(*args)
        if fault == "root":
            exchange()
        elif fault == "lock":
            (source / freeze.OWNER).rename(prior)
            (source / freeze.OWNER).touch()
        elif fault == "binding":
            (source / "database-authority.json").write_text("{}")
        return result

    def linking(src, dst, **kwargs):
        if fault == "during-link" and Path(dst).name == freeze.MARKER:
            exchange()
        link(src, dst, **kwargs)

    monkeypatch.setattr(snapshot, "_publish_snapshot", published)
    monkeypatch.setattr(os, "link", linking)
    with pytest.raises(ValueError, match="ownership lock|PostgreSQL"):
        snapshot.capture(source, vault)
    assert not (source / freeze.MARKER).exists()
    manifest = snapshot.read_manifest(vault)
    snapshot.verify_snapshot(vault, manifest)
    if fault == "during-link":
        assert json.loads((prior / freeze.MARKER).read_bytes())["source_id"] == manifest["source_id"]
    elif fault == "root":
        writable(prior)


@pytest.mark.parametrize("fault", ["marker", "lock"])
def test_snapshot_retry_detects_a_changed_freeze_during_verification(source, tmp_path, monkeypatch, fault):
    vault = tmp_path / "vault"
    original = snapshot.capture(source, vault)
    marker = source / freeze.MARKER
    expected = json.loads(marker.read_bytes())
    verify = snapshot.verify_frozen_state

    def replace(root, manifest):
        result = verify(root, manifest)
        if fault == "marker":
            expected["source_id"] = str(uuid4())
            marker.write_text(json.dumps(expected))
        else:
            (root / freeze.OWNER).rename(tmp_path / "prior-lock")
            (root / freeze.OWNER).touch()
        return result

    monkeypatch.setattr(snapshot, "verify_frozen_state", replace)
    with pytest.raises(ValueError, match="changed"):
        snapshot.capture(source, vault)
    assert json.loads(marker.read_bytes()) == expected
    assert snapshot.read_manifest(vault) == original


def test_freeze_cannot_use_a_directory_exchanged_only_while_opening(source, tmp_path, monkeypatch):
    original, replacement = tmp_path / "prior", tmp_path / "replacement"
    open_file = os.open

    def swapped(path, flags, *args, **kwargs):
        if path == source and flags & os.O_DIRECTORY:
            source.rename(original)
            source.mkdir()
            try:
                return open_file(path, flags, *args, **kwargs)
            finally:
                source.rename(replacement)
                original.rename(source)
        return open_file(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swapped)
    with pytest.raises(ValueError, match="ownership lock"):
        snapshot.capture(source, tmp_path / "vault")
    assert not list(replacement.iterdir())
    writable(source)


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


def test_snapshot_refuses_replaced_artifact_after_slow_database_checks(source, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    original = snapshot.verify_frozen_state
    payload = source / "runs/old/result"

    def replace_after_verification(root, report):
        identities = original(root, report)
        payload.rename(tmp_path / "prior")
        payload.write_bytes(b"recording")
        return identities

    monkeypatch.setattr(snapshot, "verify_frozen_state", replace_after_verification)
    with pytest.raises(ValueError, match="changed"):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists()
    writable(source)
