"""Historical verification must work without the local vault objects or a warm API cache."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifact_store.storage import ObjectVersionMissing
from local_platform.cluster_execution.artifacts import digest
from local_platform.execution_errors import VersionReadUnavailable
from local_platform.migration import artifacts
from local_platform.migration.snapshot import write_document


@pytest.fixture
def snapshot(tmp_path):
    source, upload, artifact = (str(uuid4()) for _ in range(3))
    files = [{"path": "runs/" + name, "bytes": 7, "sha256": "a" * 64, "kind": "artifact"} for name in ("a", "b")]
    frozen = {"schema": "sim-platform-domain-snapshot.v1", "source_id": source, "files": files}
    frozen["sha256"] = digest(frozen)
    write_document(tmp_path / "snapshot.json", frozen)
    metadata = {"source_id": source, "snapshot_sha256": frozen["sha256"]}
    entry = {"path": "content", "object_key": "sealed/first", "version_id": "original",
             "size_bytes": 7, "sha256": "a" * 64}
    manifest = {
        "schema_version": 1, "artifact_id": artifact, "revision": 2, "project_id": "default",
        "provenance_kind": "IMPORT",
        "provenance": {**metadata, "actor_id": "domain-import", "upload_session": upload}, "files": [entry],
    }
    rows = [dict(entry, path=f["path"], legacy_path=f["path"], digest=f["sha256"], bytes=7, kind="artifact",
                 project_id="default", artifact_id=artifact, revision=2, file_path="content", bound_digest=f["sha256"],
                 manifest=manifest, manifest_sha256=digest(manifest), upload_id=upload, actor_id="domain-import",
                 request_key="legacy:" + source + ":" + f["sha256"], provenance_kind="IMPORT", provenance=metadata,
                 file_count=1, declared_bytes=7, member="content") for f in files]
    return tmp_path, frozen, rows


class Reader:
    def __init__(self, frozen, rows):
        self.authority = {"source_id": frozen["source_id"], "snapshot_sha256": frozen["sha256"]}
        self.rows = rows
        self.db = self
        self.objects = Mock()
        self.in_transaction = False

    @contextmanager
    def _transaction(self, *, read):
        assert read and not self.in_transaction
        self.in_transaction = True
        try:
            yield
        finally:
            self.in_transaction = False

    def execute(self, sql, args=()):
        assert self.in_transaction
        if sql.startswith("SET TRANSACTION"):
            assert "READ ONLY" in sql
        elif "FROM domain_authority" in sql:
            return SimpleNamespace(fetchone=lambda: self.authority)
        else:
            assert args == (self.authority["source_id"],)
            return iter(self.rows)


def test_one_exact_read_per_object_after_closing_the_transaction(snapshot):
    vault, frozen, rows = snapshot
    store = Reader(frozen, rows)

    def exact(*args):
        assert not store.in_transaction
        assert args == ("sealed/first", "original", 7, "a" * 64)

    store.objects.exact.side_effect = exact
    full = artifacts.verify_snapshot(store, vault)
    store.objects.exact.assert_called_once()
    assert full["files"] == 2 and full["bytes"] == 14
    assert full["versions"] == 1 and full["content_bytes_read"] == full["unique_bytes"] == 7
    store.rows.reverse()
    light = artifacts.verify_snapshot(store, vault, versions_only=True)
    store.objects.confirm_version.assert_called_once_with("sealed/first", "original", 7)
    store.objects.exact.assert_called_once()
    assert light == {**full, "mode": "versions-only", "content_bytes_read": 0}


@pytest.mark.parametrize("change", [
    {"project_id": "other"}, {"path": None}, {"legacy_path": None}, {"legacy_path": "runs/other"},
    {"digest": "b" * 64}, {"bytes": 8}, {"kind": "document"}, {"member": "different"},
    {"file_path": "alias"}, {"bound_digest": "b" * 64}, {"revision": 3}, {"request_key": "stale"},
    {"actor_id": "other"}, {"provenance": {}}, {"file_count": 2}, {"version_id": "new"},
    {"version_id": "null"}, {"object_key": "other"}, {"manifest": {}}, {"manifest_sha256": "1" * 64},
])
def test_reject_incomplete_or_changed_mapping_before_reading_objects(snapshot, change):
    vault, frozen, rows = snapshot
    rows[-1].update(change)
    store = Reader(frozen, rows)
    with pytest.raises(ValueError):
        artifacts.verify_snapshot(store, vault)
    assert not store.objects.mock_calls


def test_missing_extra_or_duplicate_paths_and_mismatched_authority(snapshot):
    vault, frozen, rows = snapshot
    for entries in (rows[:1], rows + [rows[0]], []):
        with pytest.raises(ValueError):
            artifacts.verify_snapshot(Reader(frozen, entries), vault)
    store = Reader(frozen, rows)
    store.authority["snapshot_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="verified migration"):
        artifacts.verify_snapshot(store, vault)
    frozen["files"].append(frozen["files"][0])
    del frozen["sha256"]
    frozen["sha256"] = digest(frozen)
    write_document(vault / "snapshot.json", frozen)
    with pytest.raises(ValueError, match="Duplicate path"):
        artifacts.verify_snapshot(Reader(frozen, rows), vault)


@pytest.mark.parametrize("error", [ObjectVersionMissing, VersionReadUnavailable])
def test_no_fallback_to_latest_version_on_storage_failure(snapshot, error):
    vault, frozen, rows = snapshot
    store = Reader(frozen, rows)
    store.objects.confirm_version.side_effect = error("unavailable")
    with pytest.raises(error):
        artifacts.verify_snapshot(store, vault, versions_only=True)
    store.objects.exact.assert_not_called()
    store.objects.confirm_version.assert_called_once()
