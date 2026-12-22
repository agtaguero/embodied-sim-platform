"""Offline fault injection for the frozen PostgreSQL handoff and real controller locks."""

from contextlib import closing, nullcontext
from hashlib import sha256
import os
from shutil import copytree
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import materialize, postgres_backup as recovery
from local_platform.migration.materialize import BINDING, binding
from local_platform.migration.snapshot import encoded, write_document
from local_platform.persistence import postgres
from local_platform.persistence.freeze import MARKER, OWNER, claim_application_root, ownership


@pytest.fixture
def storage_guard():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE workstation_storage_guard(singleton, observed_uuid, available_bytes, observed_at)")
        yield db


@pytest.mark.parametrize("failure", [
    "valid", "missing", "wrong-source", "wrong-digest", "symlink", "legacy-freeze", "empty",
    "empty-with-binding", "empty-with-sqlite", "wrong-instance", "db-digest", "changed-on-check",
    "domain-mismatch", "replaced-instance", "lost-upload-v1", "lost-upload-v2",
    "added", "missing-file", "resized", "rewritten", "replaced", "aliased", "swapped-volume",
    "replaced-lock", "stale-document", "duplicate-record", "wrong-bytes", "activation-error",
])
def test_only_a_bootable_recovered_root_can_be_resumed(tmp_path, monkeypatch, failure, storage_guard):
    vault = tmp_path / "vault"
    files = tmp_path / "files"
    files.mkdir()
    vault.mkdir()
    migrated = not failure.startswith("empty")
    instance = str(uuid4())
    source = str(uuid4()) if migrated else None
    digest = "b" * 64 if migrated else None
    recovery_record = {
        "schema": "sim-platform-pg-backup.v2", "instance_id": instance, "source_id": source,
        "snapshot_sha256": digest, "tables": {}, "sequences": {}, "files": [], "object_revisions": [],
    }
    if failure.startswith("lost-upload"):
        # Older points could be internally consistent but omit a checked external volume.
        recovery_record["tables"]["sim_resources.resource_file_checks"] = {"rows": 1}
        if failure == "lost-upload-v1":
            recovery_record["schema"] = "sim-platform-pg-backup.v1"
            del recovery_record["object_revisions"]
    member = files / "runs/run/result.bin"
    if migrated and failure != "swapped-volume":
        member.parent.mkdir(parents=True)
        member.write_bytes(b"stable")
        row = {"path": "runs/run/result.bin", "kind": "artifact", "sha256": sha256(b"stable").hexdigest(), "bytes": 6}
        recovery_record["files"] = [row] * (2 if failure == "duplicate-record" else 1)
        if failure == "wrong-bytes":
            member.write_bytes(b"broken")
    measured = Mock(wraps=materialize.measured_stream)
    monkeypatch.setattr(materialize, "measured_stream", measured)
    write_document(vault / "recovery.json", {
        **recovery_record, "sha256": sha256(encoded(recovery_record)).hexdigest(),
    })
    root_identity = {"schema": "sim-platform-database-root.v1", "instance_id": instance}
    if failure == "wrong-instance":
        root_identity["instance_id"] = str(uuid4())
    write_document(files / "database-authority.json", root_identity)
    marker = files / BINDING
    if (migrated and failure != "missing") or failure == "empty-with-binding":
        value = binding({"source_id": source, "sha256": digest})
        if failure == "wrong-source":
            value["source_id"] = str(uuid4())
        if failure == "wrong-digest":
            value["snapshot_sha256"] = "f" * 64
        if failure == "symlink":
            write_document(tmp_path / "elsewhere", value)
            marker.symlink_to(tmp_path / "elsewhere")
        else:
            write_document(marker, value)
    if failure == "legacy-freeze":
        (files / MARKER).touch()
    if failure == "empty-with-sqlite":
        (files / "platform.sqlite3").touch()

    authority = {
        "state": "FROZEN", "instance_id": instance, "source_id": source,
        "snapshot_sha256": "e" * 64 if failure == "db-digest" else digest,
    }
    observation = [(1, str(uuid4()), 300, 123)] if migrated else []
    with storage_guard:
        storage_guard.executemany("INSERT INTO workstation_storage_guard VALUES(?,?,?,?)", observation)

    class Database:
        def transaction(self):
            return storage_guard

        def execute(self, sql):
            if sql.startswith("SELECT state,"):
                fields = sql.partition(" FROM")[0].removeprefix("SELECT ").split(",")
                return Mock(fetchone=lambda: tuple(authority[field.strip().split("::")[0]] for field in fields))
            if sql.startswith("UPDATE domain_authority SET state='ACTIVE'"):
                with pytest.raises(BlockingIOError):
                    ownership(files, exclusive=False).close()
                if failure == "activation-error":
                    raise RuntimeError("Activation failed")
                authority["state"] = "ACTIVE"
                return
            if sql.startswith("SELECT namespace"):
                return []
            if "FROM sim_resources.versions" in sql:
                return [("checked", encoded({"data": {"files": [{"sha256": "c" * 64, "size_bytes": 2}]}}))]
            if not sql.startswith("SET TRANSACTION"):
                return storage_guard.execute(sql)

    for module in (postgres, recovery):
        monkeypatch.setattr(module, "connect", lambda _: nullcontext(Database()))
        monkeypatch.setattr(module, "require_schema", lambda db: None)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(tmp_path / "unused"))
    monkeypatch.setattr(recovery, "table_evidence", lambda db: recovery_record["tables"])
    monkeypatch.setattr(recovery, "sequence_evidence", lambda db: {})
    monkeypatch.setattr(recovery, "frozen_revisions", lambda db: [])
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.delenv("SIM_PLATFORM_CLUSTER_CONFIG", raising=False)
    monkeypatch.delenv("SIM_PLATFORM_EXECUTION_BACKEND", raising=False)

    def jobs():
        if failure == "added":
            member.with_name("other").write_bytes(b"extra")
        if failure == "missing-file":
            member.unlink()
        if failure == "resized":
            member.write_bytes(b"x")
        if failure == "rewritten":
            before = member.stat()
            member.write_bytes(b"edited")
            os.utime(member, ns=(before.st_atime_ns, before.st_mtime_ns))
        if failure == "replaced":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"stable")
            replacement.replace(member)
        if failure == "aliased":
            (tmp_path / "alias").hardlink_to(member)
        if failure == "stale-document":
            stale = files / "generation/jobs/entry.json"
            stale.parent.mkdir(parents=True)
            stale.write_text("{}")
        if failure == "swapped-volume":
            prior = files.rename(tmp_path / "prior")
            copytree(prior, files)
        if failure == "replaced-lock":
            (files / OWNER).rename(tmp_path / "prior-owner")
            (files / OWNER).touch()
        if failure == "changed-on-check":
            marker.unlink()
        if failure == "domain-mismatch":
            authority["source_id"] = str(uuid4())
        if failure == "replaced-instance":
            (files / "database-authority.json").unlink()
        return []

    client = Mock(namespace="jobs", list_jobs=jobs, list_pods=lambda: [])
    if failure in {"valid", "empty"}:
        assert recovery.resume(None, vault, files, clients=[client])["state"] == "ACTIVE"
        assert storage_guard.execute("SELECT * FROM workstation_storage_guard").fetchall() == (
            [(1, None, None, None)] if migrated else []
        )
        assert measured.call_count == int(migrated)
        with claim_application_root(files):
            assert authority["state"] == "ACTIVE"
    else:
        with pytest.raises((ValueError, RuntimeError), match="resources/blobs" if failure.startswith("lost-upload") else None):
            recovery.resume(None, vault, files, clients=[client])
        assert authority["state"] == "FROZEN"
        assert storage_guard.execute("SELECT * FROM workstation_storage_guard").fetchall() == observation
        if failure in {"added", "missing-file", "resized", "rewritten", "replaced", "aliased", "wrong-bytes"}:
            measured.assert_called_once_with(member)
    with ownership(files, exclusive=True):
        pass
