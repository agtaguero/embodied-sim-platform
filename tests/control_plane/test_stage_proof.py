"""Offline import checks. No PostgreSQL or S3 credentials needed."""

from contextlib import nullcontext
from hashlib import sha256
import os
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.transfers import Transfers
from local_platform.cluster_execution.artifacts import digest
from local_platform.migration.artifacts import import_snapshot
from local_platform.migration.files import object_path
from local_platform.migration.snapshot import write_document


@pytest.fixture
def committed():
    store = Mock()
    store.open_upload.return_value = {"state": "COMMITTED", "ref": artifact_ref("default", uuid4(), 2)}
    store.resolve.return_value = {"sha256": "f" * 64}
    return store


@pytest.fixture
def reads(monkeypatch):
    """Count payload opens, including any extra hashing done by the caller."""
    opened = []
    original = os.open
    original_path = Path.open

    def record_path(path, *args, **kwargs):
        if (args[0] if args else kwargs.get("mode", "r")) == "rb":
            opened.append(path)
        return original_path(path, *args, **kwargs)

    def record(path, flags, *args, **kwargs):
        fd = original(path, flags, *args, **kwargs)
        if flags & os.O_ACCMODE == os.O_RDONLY:
            opened.append(Path(path))
        return fd

    monkeypatch.setattr(os, "open", record)
    monkeypatch.setattr(Path, "open", record_path)
    return opened


def prepare_snapshot(vault, store):
    checksum = sha256(b"weights").hexdigest()
    row = {"sha256": checksum, "bytes": 7, "kind": "artifact"}
    manifest = {"schema": "sim-platform-domain-snapshot.v1", "source_id": str(uuid4()),
                "files": [dict(row, path=key) for key in ("runs/first", "runs/second")]}
    manifest["sha256"] = digest(manifest)
    write_document(vault / "snapshot.json", manifest)
    blob = object_path(vault, checksum)
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"weights")
    store._transaction.side_effect = lambda **kwargs: nullcontext()
    inserted = {}

    def execute(sql, args=()):
        result = Mock()
        if "FROM domain_authority" in sql:
            result.fetchone.return_value = {"source_id": manifest["source_id"], "snapshot_sha256": manifest["sha256"]}
        elif "INSERT INTO historical_artifact_refs" in sql:
            inserted[args[:2]] = dict(project_id=args[2], artifact_id=args[3], revision=args[4],
                                      sha256=args[5], file_path="content")
        else:
            assert "FROM historical_artifact_refs" in sql
            result.fetchone.return_value = inserted[args]
        return result

    store.db.execute.side_effect = execute
    return blob, inserted


def test_snapshot_hashes_once_per_distinct_object_per_call(tmp_path, committed, reads):
    blob, rows = prepare_snapshot(tmp_path, committed)
    report = import_snapshot(committed, tmp_path)
    request = committed.open_upload.call_args
    checksum = sha256(b"weights").hexdigest()
    assert request.args == (
        "default", "domain-import", "legacy:" + report["source_id"] + ":" + checksum,
        [{"path": "content", "sha256": checksum, "size_bytes": 7}],
    )
    assert request.kwargs == {"metadata": {"source_id": report["source_id"],
                                            "snapshot_sha256": report["snapshot_sha256"]},
                              "provenance_kind": "IMPORT"}
    assert report["files"] == 2 and report["bytes"] == 14 and len(rows) == 2
    assert reads.count(blob) == 1 and committed.open_upload.call_count == 1
    name, duplicate = rows.values()
    assert name == duplicate
    assert import_snapshot(committed, tmp_path) == report
    assert reads.count(blob) == 2
    blob.write_bytes(b"changed")
    with pytest.raises(ValueError, match="frozen inventory"):
        import_snapshot(committed, tmp_path)
    assert committed.open_upload.call_count == 2


@pytest.mark.parametrize("change", ["same-length", "truncated", "symlink", "directory-link", "fifo"])
def test_snapshot_rejects_changed_blob_before_opening_an_upload(tmp_path, committed, change):
    blob, rows = prepare_snapshot(tmp_path, committed)
    original = blob.rename(tmp_path / "original")
    if change in {"same-length", "truncated"}:
        blob.write_bytes(b"changed" if change == "same-length" else b"x")
    elif change == "symlink":
        blob.symlink_to(original)
    elif change == "directory-link":
        parent = blob.parent.rename(tmp_path / "elsewhere")
        blob.parent.symlink_to(parent, target_is_directory=True)
        original.rename(parent / blob.name)
    else:
        os.mkfifo(blob)
    with pytest.raises(ValueError):
        import_snapshot(committed, tmp_path)
    committed.open_upload.assert_not_called()
    assert not rows


@pytest.mark.parametrize("change", ["after-request", "while-reading", "in-place", "none"])
def test_one_descriptor_and_no_binding_on_change(tmp_path, committed, monkeypatch, reads, change):
    blob, rows = prepare_snapshot(tmp_path, committed)
    from local_platform.migration import artifacts

    initial_inode = blob.stat().st_ino
    discard = Mock()
    monkeypatch.setattr(artifacts, "discard_upload", discard)

    def replace():
        other = tmp_path / "swap"
        other.write_bytes(b"changed")
        os.utime(other, ns=(blob.stat().st_atime_ns, blob.stat().st_mtime_ns))
        other.replace(blob)

    def session(*args, **kwargs):
        if change == "after-request":
            replace()
        return {"state": "OPEN", "upload_id": "upload"}

    def transfer(self, upload, project, actor, name, stream):
        assert (self.audience, upload, project, actor, name) == (
            "controller", "upload", "default", "domain-import", "content"
        )
        assert os.fstat(stream.fileno()).st_ino == initial_inode and stream.read() == b"weights"
        if change == "while-reading":
            replace()
        if change == "in-place":
            blob.write_bytes(b"changed")
            os.utime(blob, ns=(0, 0))

    committed.seal.return_value = committed.open_upload.return_value
    committed.open_upload.side_effect = session
    monkeypatch.setattr(Transfers, "put_stream", transfer)
    with nullcontext() if change == "none" else pytest.raises(ValueError, match="changed"):
        import_snapshot(committed, tmp_path)
    assert reads.count(blob) == 1
    assert committed.seal.called == bool(rows) == (change == "none")
    assert discard.call_count == int(change != "none")


@pytest.mark.parametrize("failure", [
    "overwrite", "overwrite-and-interrupt", "disappeared", "interrupted", "missing-version",
    "unreadable", "wrong-part", "coarse-clock",
])
def test_retry_invalidates_only_confirmed_dirty_uploads(committed, tmp_path, monkeypatch, failure):
    from local_platform.cluster_execution.artifact_store.storage import ObjectVersionMissing
    from local_platform.execution_errors import VersionReadUnavailable
    from local_platform.migration import artifacts, files

    blob, rows = prepare_snapshot(tmp_path, committed)
    if failure == "coarse-clock":
        monkeypatch.setattr(files, "file_stamp", lambda st: (st.st_ino, st.st_size))
    receipt = committed.open_upload.return_value
    active = {"state": "OPEN", "upload_id": "first"}
    stored, attempts, discarded = {}, [], []
    committed.open_upload.side_effect = lambda *args, **kwargs: dict(active)

    def discard(store, upload, project, actor):
        assert (store, upload, project, actor) == (committed, "first", "default", "domain-import")
        discarded.append(upload)
        active["upload_id"] = "next"

    def transfer(self, upload, project, actor, name, stream):
        attempts.append(upload)
        if len(attempts) == 1:
            if failure.startswith("overwrite") or failure == "coarse-clock":
                blob.write_bytes(b"changed")
                if failure != "coarse-clock":
                    os.utime(blob, ns=(0, 0))
            if failure == "disappeared":
                blob.unlink()
            stored[upload] = b"changed" if failure == "wrong-part" else stream.read()
            if failure in {"overwrite-and-interrupt", "interrupted"}:
                raise OSError("offline")
        elif upload not in stored:
            stored[upload] = stream.read()

    def seal(upload, project, actor):
        if failure == "missing-version" and upload == "first":
            raise ObjectVersionMissing("absent")
        if failure == "unreadable" and len(attempts) == 1:
            raise VersionReadUnavailable("temporary")
        if stored[upload] != b"weights":
            raise ValueError("Stored artifact checksum differs")
        return receipt

    committed.seal.side_effect = seal
    monkeypatch.setattr(artifacts, "discard_upload", discard)
    monkeypatch.setattr(Transfers, "put_stream", transfer)
    resumable = failure in {"interrupted", "unreadable"}
    error = {"interrupted": OSError, "unreadable": VersionReadUnavailable,
             "missing-version": ObjectVersionMissing}.get(failure, ValueError)
    with pytest.raises(error):
        import_snapshot(committed, tmp_path)
    assert not rows
    if failure.startswith("overwrite") or failure in {"disappeared", "coarse-clock"}:
        blob.write_bytes(b"weights")
    assert import_snapshot(committed, tmp_path)["files"] == 2 and len(rows) == 2
    assert discarded == ([] if resumable else ["first"])
    assert attempts == ["first", "first" if resumable else "next"]


def test_change_on_committed_replay_never_discards_a_revision(committed, tmp_path, monkeypatch):
    from local_platform.migration import artifacts

    blob, rows = prepare_snapshot(tmp_path, committed)
    discard = Mock()
    monkeypatch.setattr(artifacts, "discard_upload", discard)

    def resume(*args, **kwargs):
        blob.write_bytes(b"changed")
        os.utime(blob, ns=(0, 0))
        return committed.open_upload.return_value

    committed.open_upload.side_effect = resume
    with pytest.raises(ValueError, match="changed"):
        import_snapshot(committed, tmp_path)
    discard.assert_not_called()
    assert not rows


@pytest.fixture
def restore_batch(tmp_path):
    vault, target = tmp_path / "vault", tmp_path / "target"
    records = []
    for kind, names, payload in (
        ("document", ["generation/jobs/a.json", "generation/jobs/b.json"], b"{}"),
        ("artifact", ["runs/a", "runs/b"], b"recording"),
        ("artifact", ["runs/z"], b""),
    ):
        checksum = sha256(payload).hexdigest()
        path = object_path(vault, checksum)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        records.extend(dict(path=n, kind=kind, sha256=checksum, bytes=len(payload)) for n in names)
    manifest = dict(schema="sim-platform-domain-snapshot.v1", source_id=str(uuid4()),
                    databases={}, history={}, files=records)
    manifest["sha256"] = digest(manifest)
    write_document(vault / "snapshot.json", manifest)
    return vault, target, manifest


def test_restore_checks_each_copy_once_and_rechecks_the_vault_on_retry(restore_batch, reads):
    from local_platform.migration.materialize import materialize

    vault, target, manifest = restore_batch
    doc, recording, empty = (object_path(vault, manifest["files"][i]["sha256"]) for i in (0, 2, 4))
    binding = materialize(vault, target)
    assert [reads.count(path) for path in (doc, recording, empty)] == [1, 2, 1]
    assert not (target / "generation").exists() and (target / "runs/z").read_bytes() == b""
    assert not (target / "runs/a").samefile(target / "runs/b")
    (target / "runs/a").write_bytes(b"later")
    reads.clear()
    assert materialize(vault, target) == binding
    assert [reads.count(path) for path in (doc, recording, empty)] == [1, 1, 1]
    assert (target / "runs/a").read_bytes() == b"later" and (target / "runs/b").read_bytes() == b"recording"
    recording.write_bytes(b"different")
    with pytest.raises(ValueError, match="Snapshot object"):
        materialize(vault, target)
    assert (target / "runs/a").read_bytes() == b"later"


@pytest.mark.parametrize("receipt", [
    "intact", "replaced-file", "missing", "wrong-source", "damaged", "symlink", "hardlink", "non-private",
    "directory", "oversized", "exposed-root",
])
def test_activation_reuses_only_the_exact_private_hydration_stamps(restore_batch, reads, receipt):
    from local_platform.migration.materialize import BINDING, STAMPS, check_hydrated_files, materialize

    vault, target, manifest = restore_batch
    materialize(vault, target)
    rows = [(r["path"], r["sha256"], r["bytes"]) for r in manifest["files"] if r["kind"] == "artifact"]
    stamps = target / STAMPS
    if receipt == "replaced-file":
        replacement = target / "new"
        replacement.write_bytes(b"recording")
        replacement.replace(target / "runs/b")
    elif receipt == "missing":
        stamps.unlink()
    elif receipt == "wrong-source":
        manifest["source_id"] = str(uuid4())
    elif receipt == "damaged":
        stamps.write_bytes(b"{")
    elif receipt == "directory":
        stamps.rename(target / "moved")
        stamps.mkdir()
    elif receipt == "oversized":
        stamps.write_bytes(stamps.read_bytes() + b" " * 4096)
    elif receipt == "exposed-root":
        target.chmod(0o750)
    elif receipt == "symlink":
        stamps.symlink_to(stamps.rename(target / "redirect"))
    elif receipt == "hardlink":
        (target / "redirect").hardlink_to(stamps)
    elif receipt == "non-private":
        stamps.chmod(0o640)
    reads.clear()
    check_hydrated_files(target, manifest, rows)
    expected = {"intact": [0, 0, 0], "replaced-file": [0, 1, 0]}.get(receipt, [1, 1, 1])
    cutoff = (target / BINDING).lstat().st_ctime_ns
    for i, (key, _, _) in enumerate(rows):
        if (target / key).lstat().st_ctime_ns >= cutoff:
            expected[i] = 1
    assert [reads.count(target / key) for key, _, _ in rows] == expected


def test_activation_never_trusts_the_same_timestamp_tick(restore_batch, monkeypatch, reads):
    from local_platform.migration.materialize import BINDING, check_hydrated_files, materialize

    vault, target, manifest = restore_batch
    original = Path.lstat
    old = {}

    def same_tick(path):
        if path.name == BINDING:
            # The binding, copying and a post-publication update all fell on one filesystem tick.
            return old.get("copy") or original(path.parent / "runs/b")
        if path == target / "runs/b" and old:
            return old["copy"]
        return original(path)

    monkeypatch.setattr(Path, "lstat", same_tick)
    materialize(vault, target)
    member = target / "runs/b"
    old["copy"] = member.stat()
    member.write_bytes(b"tampering")
    rows = [(r["path"], r["sha256"], r["bytes"]) for r in manifest["files"] if r["kind"] == "artifact"]
    reads.clear()
    with pytest.raises(ValueError, match="Changed hydrated artifact"):
        check_hydrated_files(target, manifest, rows)
    assert reads.count(member) == 1


@pytest.mark.parametrize("failure", ["document", "artifact", "later", "conflict", "missing"])
def test_failed_restore_never_publishes_a_partial_root(restore_batch, failure, monkeypatch):
    from local_platform.migration import files
    from local_platform.migration.materialize import materialize

    vault, target, manifest = restore_batch
    row = manifest["files"][0 if failure == "document" else 2]
    path = object_path(vault, row["sha256"])
    if failure == "later":
        measure = files.stream_digest

        def swap(blob, sink=None):
            data = measure(blob, sink)
            if blob == path and sink is not None:
                path.write_bytes(b"different")
            return data

        monkeypatch.setattr(files, "stream_digest", swap)
    elif failure == "conflict":
        manifest["files"][3]["bytes"] += 1
        del manifest["sha256"]
        manifest["sha256"] = digest(manifest)
        write_document(vault / "snapshot.json", manifest)
    elif failure == "missing":
        path.unlink()
    else:
        path.write_bytes(b"[]" if failure == "document" else b"different")
    with pytest.raises((ValueError, FileNotFoundError)):
        materialize(vault, target)
    assert not target.exists() and not list(target.parent.glob(".migration-files-*"))
