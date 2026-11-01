"""Transactional local metadata persistence; no simulator or artifact file access."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading


class Repository:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(directory / "data-assets.sqlite3", check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS assets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS versions (
                id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id),
                version INTEGER NOT NULL, created_at TEXT NOT NULL,
                descriptor TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL,
                benchmark_id TEXT, publication_kind TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
                UNIQUE(asset_id, version)
            );
            CREATE INDEX IF NOT EXISTS versions_asset ON versions(asset_id, version DESC);
            CREATE INDEX IF NOT EXISTS versions_scope ON versions(benchmark_id, publication_kind);
            CREATE TABLE IF NOT EXISTS parents (
                child_id TEXT NOT NULL REFERENCES versions(id),
                parent_id TEXT NOT NULL REFERENCES versions(id),
                PRIMARY KEY(child_id, parent_id), CHECK(child_id != parent_id)
            );
            CREATE TABLE IF NOT EXISTS external_references (
                version_id TEXT NOT NULL REFERENCES versions(id),
                owner_kind TEXT NOT NULL, owner_id TEXT NOT NULL,
                PRIMARY KEY(version_id, owner_kind, owner_id)
            );
            CREATE TABLE IF NOT EXISTS family_splits (
                family_id TEXT PRIMARY KEY, split TEXT NOT NULL CHECK(split IN ('TRAIN','DEV','TEST'))
            );
            CREATE TABLE IF NOT EXISTS official_registrations (
                source_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id)
            );
            CREATE TABLE IF NOT EXISTS idempotency (
                operation TEXT NOT NULL, key TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                response_json TEXT NOT NULL, PRIMARY KEY(operation,key)
            );
            CREATE TRIGGER IF NOT EXISTS immutable_version
                BEFORE UPDATE OF id,asset_id,version,created_at,descriptor,descriptor_sha256,benchmark_id,publication_kind ON versions
                BEGIN SELECT RAISE(ABORT,'Version descriptions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS retained_version BEFORE DELETE ON versions
                BEGIN SELECT RAISE(ABORT,'Registered lineage is retained; archive instead'); END;
        """)
        self.db.commit()

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def close(self):
        with self.lock:
            self.db.close()
