"""Single-node transactional resource metadata storage, independent of runtime data."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import threading
from local_platform.persistence.domain import connect_domain, local_schema


class ResourceRepository:
    def __init__(self, data_dir: Path):
        directory = Path(data_dir) / "resources"
        directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = connect_domain(directory / "resources.sqlite3", "resources")


        local_schema(self.db, """
            CREATE TABLE IF NOT EXISTS resources (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, next_revision INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS versions (
                id TEXT PRIMARY KEY, resource_id TEXT NOT NULL REFERENCES resources(id),
                revision INTEGER NOT NULL, document TEXT NOT NULL,
                UNIQUE(resource_id, revision)
            );
            CREATE TABLE IF NOT EXISTS resource_references (
                source_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
                target_id TEXT NOT NULL REFERENCES versions(id) ON DELETE RESTRICT,
                path TEXT NOT NULL, PRIMARY KEY(source_id, path)
            );
            CREATE TABLE IF NOT EXISTS resource_external_references (
                owner_kind TEXT NOT NULL, owner_id TEXT NOT NULL,
                target_id TEXT NOT NULL REFERENCES versions(id) ON DELETE RESTRICT,
                PRIMARY KEY(owner_kind,owner_id,target_id)
            );
            CREATE TABLE IF NOT EXISTS resource_deletions (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS resource_references_target ON resource_references(target_id);
        """)
        self.db.commit()

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def close(self):
        with self.lock:
            self.db.close()

    def get(self, resource_id, version_id=None):
        with self.lock:
            if version_id:
                row = self.db.execute("SELECT document FROM versions WHERE resource_id=? AND id=?",
                                      (resource_id, version_id)).fetchone()
            else:
                row = self.db.execute("SELECT document FROM versions WHERE resource_id=? ORDER BY revision DESC LIMIT 1",
                                      (resource_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def by_version(self, version_id):
        with self.lock:
            row = self.db.execute("SELECT document FROM versions WHERE id=?", (version_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def versions(self, resource_id):
        with self.lock:
            return [json.loads(row[0]) for row in self.db.execute(
                "SELECT document FROM versions WHERE resource_id=? ORDER BY revision DESC", (resource_id,))]

    def list(self, kind, query, tag, page, page_size, asset_type=None, origin=None):
        filters, args = [], []
        if kind:
            filters.append("r.kind=?"); args.append(kind)
        if asset_type:
            filters.append("r.kind='asset' AND json_extract(v.document, '$.data.asset_type')=?")
            args.append(asset_type)
        if origin:
            filters.append("json_extract(v.document, '$.source.origin')=?")
            args.append(origin)
        if query:
            filters.append("instr(lower(r.id || ' ' || json_extract(v.document, '$.name') || ' ' || json_extract(v.document, '$.description')), lower(?)) > 0")
            args.append(query)
        if tag:
            filters.append("EXISTS (SELECT 1 FROM json_each(v.document, '$.tags') WHERE value=?)")
            args.append(tag)
        condition = " AND " + " AND ".join(filters) if filters else ""
        base = (" FROM resources r JOIN versions v ON v.resource_id=r.id WHERE v.revision="
                "(SELECT MAX(w.revision) FROM versions w WHERE w.resource_id=r.id)" + condition)
        with self.lock:
            total = self.db.execute("SELECT COUNT(*)" + base, args).fetchone()[0]
            offset = (page - 1) * page_size
            if offset >= total:
                return [], total
            rows = self.db.execute("SELECT v.document" + base + " ORDER BY json_extract(v.document,'$.created_at') DESC, r.id LIMIT ? OFFSET ?",
                                   [*args, page_size, offset])
            return [json.loads(row[0]) for row in rows], total

    def deleted_content(self, resource_id, content_sha256):
        with self.lock:
            row = self.db.execute(
                "SELECT document FROM resource_deletions WHERE json_extract(document,'$.resource.resource_id')=? "
                "AND json_extract(document,'$.resource.content_sha256')=? ORDER BY created_at DESC LIMIT 1",
                (resource_id, content_sha256),
            ).fetchone()
            return json.loads(row[0])["resource"] if row else None

    def next_revision(self, resource_id):
        row = self.db.execute("SELECT next_revision FROM resources WHERE id=?", (resource_id,)).fetchone()
        return row[0] if row else 1

    def insert(self, record, references):
        self.db.execute("INSERT INTO resources(id,kind,next_revision) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
                        (record["resource_id"], record["kind"], record["revision"] + 1))
        self.db.execute("UPDATE resources SET next_revision=? WHERE next_revision<? AND id=?",
                        (record["revision"] + 1, record["revision"] + 1, record["resource_id"]))
        self.db.execute("INSERT INTO versions(id,resource_id,revision,document) VALUES(?,?,?,?)",
                        (record["version_id"], record["resource_id"], record["revision"],
                         json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)))
        self.db.executemany("INSERT INTO resource_references(source_id,target_id,path) VALUES(?,?,?)",
                            [(record["version_id"], ref["version_id"], path) for path, ref in references])

    def incoming(self, version_ids):
        if not version_ids:
            return []
        placeholders = ",".join("?" for _ in version_ids)
        with self.lock:
            rows = self.db.execute("SELECT v.document, ref.path FROM resource_references ref JOIN versions v ON v.id=ref.source_id "
                                   f"WHERE ref.target_id IN ({placeholders}) ORDER BY ref.source_id, ref.path", version_ids)
            return [(json.loads(row[0]), row[1]) for row in rows]

    def delete_versions(self, version_ids):
        placeholders = ",".join("?" for _ in version_ids)
        # Caller has checked external incoming references in this same transaction.
        self.db.execute(f"DELETE FROM resource_references WHERE source_id IN ({placeholders})", version_ids)
        self.db.execute(f"DELETE FROM versions WHERE id IN ({placeholders})", version_ids)
        self.db.execute("DELETE FROM resources WHERE NOT EXISTS(SELECT 1 FROM versions WHERE resource_id=resources.id)")

    def pin(self, owner_kind, owner_id, version_id):
        self.db.execute("INSERT INTO resource_external_references VALUES(?,?,?)", (owner_kind, owner_id, version_id))

    def unpin(self, owner_kind, owner_id):
        self.db.execute("DELETE FROM resource_external_references WHERE owner_kind=? AND owner_id=?", (owner_kind, owner_id))

    def external_incoming(self, version_ids):
        if not version_ids:
            return []
        with self.lock:
            placeholders = ",".join("?" for _ in version_ids)
            return [dict(row) for row in self.db.execute(
                f"SELECT owner_kind,owner_id,target_id AS version_id FROM resource_external_references WHERE target_id IN ({placeholders})",
                version_ids)]
