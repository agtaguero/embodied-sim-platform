"""Exercise SQLite handoff and rollback fences without external databases."""

from contextlib import closing, nullcontext
import json
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import reverse
from local_platform.migration.materialize import materialize
from local_platform.migration.snapshot import capture, database_snapshot, historical_snapshot
from local_platform.migration.tables import domain_tables, measure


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
    assert reverse.reverse(None, vault, live, restored)["source_id"] == manifest["source_id"]
    assert (restored / new).read_bytes() == b"after cutover"
    assert not (restored / old).exists()
