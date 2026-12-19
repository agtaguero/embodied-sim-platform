"""Offline import checks. No PostgreSQL or S3 credentials needed."""

from contextlib import closing, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.benchmark_resources.publish_catalog import SCHEMA, publish_catalog
from local_platform.cluster_execution.artifact_store.bundles import freeze_inputs
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.materialize import ImportSource, import_files
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.transfers import Transfers
from local_platform.cluster_execution.artifacts import MANIFEST_FILE, digest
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


def test_bundle_reuses_measured_bytes_in_manifest_and_upload(tmp_path, committed, reads):
    blob = tmp_path / "weights"
    blob.write_bytes(b"weights")
    payload = freeze_inputs(committed, {"net": blob, "notes": b""}, {}, storage_mib=1)
    files = committed.open_upload.call_args.args[3]
    expected = [{"path": name, "sha256": sha256(data).hexdigest(), "size_bytes": len(data)}
                for name, data in [("net", b"weights"), ("notes", b"")]]
    assert reads.count(blob) == 1
    assert files[:2] == [dict(item, path="files/" + item["path"]) for item in expected]
    assert payload["input_manifest_sha256"] == digest(expected)
    assert files[-1] == payload["inputs"] and files[-1]["path"] == MANIFEST_FILE


@pytest.mark.parametrize("change", ["before-request", "before-transfer", "while-reading", "in-place", "none"])
def test_reject_replacement_or_edit_before_seal(tmp_path, committed, monkeypatch, change):
    path = tmp_path / "model"
    path.write_bytes(b"first")
    source = ImportSource(path)
    source.identity["sha256"] = "0" * 64

    def replace():
        other = tmp_path / "swap"
        other.write_bytes(b"other")
        os.utime(other, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
        other.replace(path)

    def session(*args, **kwargs):
        assert args[3][0]["sha256"] == sha256(b"first").hexdigest()
        if change == "before-transfer":
            replace()
        return {"state": "OPEN", "upload_id": "upload"}

    def transfer(self, upload, project, actor, name, stream):
        assert stream.read() == b"first"
        if change == "while-reading":
            replace()
        if change == "in-place":
            path.write_bytes(b"other")
            os.utime(path, ns=(0, 0))

    committed.open_upload.side_effect = session
    monkeypatch.setattr(Transfers, "put_stream", transfer)
    if change == "before-request":
        replace()
    with nullcontext() if change == "none" else pytest.raises(ValueError, match="Artifact changed"):
        import_files(committed, "default", "owner", "run", {"member": source}, metadata={})
    assert committed.open_upload.called == (change != "before-request")
    assert committed.seal.called == (change == "none")


def test_resource_inventory_through_staging(tmp_path, committed, reads):
    from local_platform.migration.resource_catalog import inventory
    from local_platform.resources.models import ResourceContent
    from local_platform.resources.service import ResourceService
    from tests.resources.test_resource_files import XML, asset

    with closing(ResourceService(tmp_path)) as service:
        service.create(ResourceContent.model_validate(asset()))
    root = tmp_path / "resources"
    checksum = sha256(XML).hexdigest()
    blob = root / "blobs" / checksum
    blob.parent.mkdir()
    blob.write_bytes(XML)
    with closing(sqlite3.connect(root / "resources.sqlite3")) as conn:
        inputs = inventory(conn, root)
    files = DomainFiles(committed, tmp_path)
    with pytest.raises(ValueError, match="frozen declaration"):
        files.stage_blob(inputs[checksum], checksum, len(XML) + 1)
    committed.open_upload.assert_not_called()
    files.stage_blob(inputs[checksum], checksum, len(XML))
    assert reads.count(blob) == 1
    committed.open_upload.assert_called_once()


def test_unpacked_catalogue_matches_measured_inputs(tmp_path, committed, reads):
    root = tmp_path / "catalog"
    (root / "blobs").mkdir(parents=True)
    checksum = sha256(b"mesh").hexdigest()
    blob = root / "blobs" / checksum
    blob.write_bytes(b"mesh")
    bundle = {"files": [{"sha256": checksum, "size_bytes": 4}]}
    index = {"benchmark": "libero", "schema": SCHEMA, "panda": None, "assets": [{"id": "a"}],
             "packages": {"a": {"bundle": bundle}}}
    raw = json.dumps(index).encode()
    (root / "catalog.json").write_bytes(raw)
    files = [{"path": name, "object_key": name, "version_id": "1", "size_bytes": len(data),
              "sha256": sha256(data).hexdigest()} for name, data in [("catalog.json", raw), ("blobs/" + checksum, b"mesh")]]
    committed.resolve.return_value.update(files=files)
    committed.objects.exact.side_effect = lambda *args, output: output.write(raw)
    assert publish_catalog(committed, root)["files"] == 2
    assert reads.count(blob) == 1
    blob.write_bytes(b"oops")
    with pytest.raises(ValueError, match="differs from its declaration"):
        publish_catalog(committed, root)
    committed.open_upload.assert_called_once()
