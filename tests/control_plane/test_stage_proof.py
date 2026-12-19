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
    initial_inode = blob.stat().st_ino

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
