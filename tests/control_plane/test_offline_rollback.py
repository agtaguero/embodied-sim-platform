"""Exercise SQLite handoff and rollback fences without external databases."""

from contextlib import closing, nullcontext
import json
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import importer, reverse
from local_platform.migration.files import object_path
from local_platform.migration.materialize import materialize
from local_platform.migration.snapshot import capture, database_snapshot, historical_snapshot, verify_snapshot
from local_platform.migration.tables import domain_tables, measure


@pytest.mark.parametrize("changed", ["document", "history", "line-order", "last-newline"])
def test_import_uses_only_the_bytes_checked_in_the_write_transaction(tmp_path, changed):
    source, vault = tmp_path / "source", tmp_path / "vault"
    (source / "generation").mkdir(parents=True)
    document = b'{"value":"old"}'
    (source / "generation/dataset-pins.json").write_bytes(document)
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(source / "cluster-attempts.sqlite3")) as db, db:
        db.execute("CREATE TABLE old_records(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO old_records VALUES(1, 'old'), (2, 'old')")
    manifest = capture(source, vault)
    verify_snapshot(vault, manifest)
    path = (object_path(vault, manifest["files"][0]["sha256"]) if changed == "document"
            else vault / manifest["history"]["cluster"]["snapshot"])
    original = path.read_bytes()
    replacement = original.replace(b'"old"', b'"new"')
    if changed == "line-order":
        replacement = b"".join(reversed(original.splitlines(keepends=True)))
    elif changed == "last-newline":
        replacement = original[:-1]
    assert original != replacement
    path.write_bytes(replacement)

    class Target(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            return super().execute(statement.replace("%s", "?"), parameters)

    with closing(sqlite3.connect(":memory:", factory=Target)) as target:
        target.executescript("""
            CREATE TABLE historical_files(source_id, path, digest, bytes, kind, PRIMARY KEY(source_id, path));
            CREATE TABLE domain_documents(namespace, name, contents, sha256, PRIMARY KEY(namespace, name));
            CREATE TABLE historical_records(source_id, domain, collection, key, document, digest,
                                             PRIMARY KEY(source_id, domain, collection, key));
        """)
        with pytest.raises(ValueError, match="bytes changed"), target:
            importer.copy_files(target, vault, manifest)
            importer.copy_history(target, vault, manifest)
        for table in ("historical_files", "domain_documents", "historical_records"):
            assert target.execute("SELECT 1 FROM " + table).fetchone() is None
        path.write_bytes(original)
        with target:
            importer.copy_files(target, vault, manifest)
            importer.copy_history(target, vault, manifest)
        assert target.execute("SELECT contents FROM domain_documents").fetchone() == (document,)
        rows = target.execute("SELECT document FROM historical_records ORDER BY key")
        assert [json.loads(row[0]) for row in rows] == [{"id": i, "value": "old"} for i in (1, 2)]


def test_literal_sqlite_prefix_is_not_a_wildcard(tmp_path):
    from local_platform.migration.resource_catalog import source_write_window

    name = "db.sqlite3"
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with closing(sqlite3.connect(tmp_path / name)) as db, db:
        db.execute("CREATE TABLE sqliteJobs(id INTEGER PRIMARY KEY AUTOINCREMENT, detail TEXT)")
        db.execute("INSERT INTO sqliteJobs(detail) VALUES ('kept')")
        assert db.execute("SELECT * FROM sqlite_sequence").fetchall() == [("sqliteJobs", 1)]
    record = database_snapshot(tmp_path, vault, "runs", name)
    history = historical_snapshot(tmp_path, vault, "capacity", name)
    assert record["tables"] == {"sqliteJobs": measure([(1, "kept")])}
    assert history["count"] == 1
    assert json.loads((vault / history["snapshot"]).read_bytes()) == {
        "collection": "sqliteJobs", "key": [1], "document": {"id": 1, "detail": "kept"}
    }
    db_path = vault / record["snapshot"]
    target = Mock()
    target.execute.return_value.fetchall.return_value = []
    with closing(sqlite3.connect(db_path)) as db, pytest.raises(ValueError, match="sim_runs.sqliteJobs"):
        domain_tables(db, target, "sim_runs", snapshot=record)
    with pytest.raises(ValueError, match="schema changed"), source_write_window(tmp_path / name, db_path, {}, {}):
        pytest.fail("An extra application table must stop resource migration")


def test_reverse_requires_the_frozen_instance_and_snapshot(tmp_path, monkeypatch):
    source, vault, live, spare, restored = (tmp_path / k for k in ("source", "vault", "live", "spare", "restored"))
    old, new = "runs/old/recording.mp4", "runs/new/log.txt"
    (source / old).parent.mkdir(parents=True)
    (source / old).write_bytes(b"old")
    with closing(sqlite3.connect(source / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    with closing(sqlite3.connect(source / "cluster-attempts.sqlite3")) as db, db:
        db.execute("CREATE TABLE evidence(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO evidence VALUES(1, 'old')")
    manifest = capture(source, vault)
    for root in (live, spare):
        materialize(vault, root)
    (live / new).parent.mkdir(parents=True)
    (live / new).write_bytes(b"after cutover")
    (live / old).unlink()
    instance = str(uuid4())

    def bind(root, identity):
        (root / "database-authority.json").write_text(json.dumps({
            "schema": "sim-platform-database-root.v1", "instance_id": identity
        }))

    bind(live, instance)
    authority = {
        "state": "FROZEN", "source_id": manifest["source_id"],
        "instance_id": instance, "snapshot_sha256": manifest["sha256"],
    }

    # Only the PostgreSQL session is simulated. Hydration, file inventory,
    # deletion and reverse publication all operate on real private file roots.
    class Database:
        transaction = nullcontext

        def execute(self, query, args=()):
            if "FROM domain_authority" in query:
                fields = query.partition("FROM")[0].removeprefix("SELECT ").strip().split(",")
                return Mock(fetchone=lambda: tuple(authority[k.strip().partition("::")[0]] for k in fields))
            if "FROM domain_documents" in query:
                return []
            if "FROM pg_catalog.pg_tables" in query:
                return Mock(fetchall=lambda: [])
            if "FROM remote_attempts" in query:
                return Mock(fetchone=lambda: native_attempt)
            assert "FROM tasks" in query or "FROM artifact_uploads" in query
            return Mock(fetchone=lambda: None)

    monkeypatch.setattr(reverse, "connect", lambda credential: nullcontext(Database()))
    monkeypatch.setattr(reverse, "require_schema", lambda db: None)
    alias = tmp_path / "redirect"
    alias.symlink_to(live, target_is_directory=True)
    for nested in (vault / "restored", alias / "restored"):
        with pytest.raises(ValueError, match="separate new destination"):
            reverse.reverse(None, vault, live, nested)
        assert not nested.exists()
    with pytest.raises(ValueError, match="another database"):
        reverse.reverse(None, vault, spare, restored)
    assert not restored.exists()
    bind(spare, str(uuid4()))
    with pytest.raises(ValueError, match="another database"):
        reverse.reverse(None, vault, spare, restored)
    assert not restored.exists()
    authority["snapshot_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="frozen"):
        reverse.reverse(None, vault, live, restored)
    assert not restored.exists()
    authority["snapshot_sha256"] = manifest["sha256"]
    # Legacy controller calls can create attempts outside the versioned task ledger.
    native_attempt = (1,)
    with pytest.raises(ValueError, match="attempt history"):
        reverse.reverse(None, vault, live, restored)
    assert not restored.exists()
    native_attempt = None
    history = vault / manifest["history"]["cluster"]["snapshot"]
    original = history.read_bytes()
    with monkeypatch.context() as patch:
        def change_history(vault, manifest):
            verify_snapshot(vault, manifest)
            history.write_bytes(original.replace(b'"old"', b'"new"'))
        patch.setattr(reverse, "verify_snapshot", change_history)
        with pytest.raises(ValueError, match="bytes changed"):
            reverse.reverse(None, vault, live, restored)
        assert not restored.exists()
    history.write_bytes(original)
    assert reverse.reverse(None, vault, live, restored)["source_id"] == manifest["source_id"]
    assert (restored / "migration-history" / history.name).read_bytes() == original
    assert (restored / new).read_bytes() == b"after cutover"
    assert not (restored / old).exists()
    # A restore followed by another forward migration must retain the original evidence
    # without reactivating its SQLite attempt store or old worker credentials.
    retry = tmp_path / "retry"
    with pytest.raises(ValueError, match="history-from"):
        capture(restored, retry)
    again = capture(restored, retry, history_from=(vault, manifest["sha256"]))
    assert again["source_id"] != manifest["source_id"] and not again["history"]
    records = again["retained_history"][manifest["source_id"]]["history"]
    assert records["cluster"]["count"] == 1
    assert (retry / records["cluster"]["snapshot"]).read_bytes() == original == history.read_bytes()
    assert not (restored / "cluster-attempts.sqlite3").exists()
    assert [item["path"] for item in again["files"]] == [new]
    verify_snapshot(retry, again)
