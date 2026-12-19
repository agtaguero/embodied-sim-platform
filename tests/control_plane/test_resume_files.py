"""Offline fault injection for the frozen PostgreSQL handoff and real controller locks."""

from contextlib import nullcontext
from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import postgres_backup as recovery
from local_platform.migration.materialize import BINDING, binding
from local_platform.migration.snapshot import encoded, write_document
from local_platform.persistence import postgres
from local_platform.persistence.freeze import MARKER, claim_application_root, ownership


@pytest.mark.parametrize("failure", [
    "valid", "missing", "wrong-source", "wrong-digest", "symlink", "legacy-freeze", "empty",
    "empty-with-binding", "empty-with-sqlite", "wrong-instance", "db-digest", "changed-on-check",
    "domain-mismatch", "replaced-instance",
])
def test_only_a_bootable_recovered_root_can_be_resumed(tmp_path, monkeypatch, failure):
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

    class Database:
        transaction = nullcontext

        def execute(self, sql):
            if sql.startswith("SELECT state,"):
                fields = sql.partition(" FROM")[0].removeprefix("SELECT ").split(",")
                return Mock(fetchone=lambda: tuple(authority[field.strip().split("::")[0]] for field in fields))
            if sql.startswith("UPDATE domain_authority SET state='ACTIVE'"):
                with pytest.raises(BlockingIOError):
                    ownership(files, exclusive=False).close()
                authority["state"] = "ACTIVE"
                return
            if sql.startswith("SELECT namespace"):
                return []
            assert sql.startswith("SET TRANSACTION")

    for module in (postgres, recovery):
        monkeypatch.setattr(module, "connect", lambda _: nullcontext(Database()))
        monkeypatch.setattr(module, "require_schema", lambda db: None)
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(tmp_path / "unused"))
    monkeypatch.setattr(recovery, "table_evidence", lambda db: {})
    monkeypatch.setattr(recovery, "sequence_evidence", lambda db: {})
    monkeypatch.setattr(recovery, "frozen_revisions", lambda db: [])
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.delenv("SIM_PLATFORM_CLUSTER_CONFIG", raising=False)
    monkeypatch.delenv("SIM_PLATFORM_EXECUTION_BACKEND", raising=False)

    def jobs():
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
        with claim_application_root(files):
            assert authority["state"] == "ACTIVE"
    else:
        with pytest.raises((ValueError, RuntimeError)):
            recovery.resume(None, vault, files, clients=[client])
        assert authority["state"] == "FROZEN"
    with ownership(files, exclusive=True):
        pass
