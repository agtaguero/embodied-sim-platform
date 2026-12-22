"""Checked, resumable loading of a frozen source into a single PostgreSQL authority."""

from __future__ import annotations

from contextlib import ExitStack, closing
from hashlib import sha256
import json
import os
from pathlib import Path

from local_platform.persistence.freeze import ordinary_path, snapshot_connection
from local_platform.persistence.postgres import connect, require_schema
from .files import generation_document, object_path, regular_stream, verify_frozen_records
from .handoff import frozen_source, prepare_activation
from .history import entries
from .readback import verify_datasets, verify_documents
from .snapshot import encoded, read_manifest, verify_frozen_databases, verify_snapshot
from .tables import domain_tables, import_table


def sql_identity(relative):
    if not generation_document(relative):
        raise ValueError("Unknown document namespace in frozen source")
    parts = Path(relative).parts
    return (parts[1], parts[2]) if len(parts) == 3 else ("generation", parts[1])


def copy_files(db, vault, manifest):
    source = manifest["source_id"]
    for record in manifest["files"]:
        identity = (source, record["path"])
        previous = db.execute(
            "SELECT digest,bytes,kind FROM historical_files WHERE source_id=%s AND path=%s", identity
        ).fetchone()
        expected = (record["sha256"], record["bytes"], record["kind"])
        if previous is None:
            db.execute(
                "INSERT INTO historical_files(source_id,path,digest,bytes,kind) VALUES(%s,%s,%s,%s,%s)",
                (*identity, *expected),
            )
        elif previous != expected:
            raise ValueError("Changed historical file binding")
        if record["kind"] == "document":
            ident = sql_identity(record["path"])
            with regular_stream(object_path(vault, record["sha256"])) as (stream, info):
                if info.st_size != record["bytes"]:
                    raise ValueError("Generation document bytes changed")
                payload = stream.read(record["bytes"] + 1)
            if len(payload) != record["bytes"] or sha256(payload).hexdigest() != record["sha256"]:
                raise ValueError("Generation document bytes changed")
            json.loads(payload)
            db.execute(
                """INSERT INTO domain_documents(namespace,name,contents,sha256) VALUES(%s,%s,%s,%s)
                ON CONFLICT (namespace,name) DO NOTHING""",
                (*ident, payload, record["sha256"]),
            )
            current = db.execute(
                "SELECT contents,sha256 FROM domain_documents WHERE namespace=%s AND name=%s", ident
            ).fetchone()
            if current != (payload, record["sha256"]):
                raise ValueError("Changed generation document at import")


def copy_history(db, vault, manifest):
    for source_id, domain, record in entries(manifest):
        # Bind the transaction to the raw rows it consumed, including JSONL order and framing.
        checksum, size, count = sha256(), 0, 0
        with regular_stream(vault / record["snapshot"]) as (stream, info):
            if info.st_size != record["bytes"]:
                raise ValueError("Historical snapshot bytes changed")
            for line in stream:
                checksum.update(line)
                size += len(line)
                count += 1
                item = json.loads(line)
                raw = encoded(item["document"])
                document = (raw.decode(), sha256(raw).hexdigest())
                identity = (source_id, domain, item["collection"], encoded(item["key"]).decode())
                db.execute(
                    """INSERT INTO historical_records(source_id,domain,collection,key,document,digest)
                    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (*identity, *document),
                )
                row = db.execute(
                    """SELECT document,digest FROM historical_records WHERE
                    source_id=%s AND domain=%s AND collection=%s AND key=%s""",
                    identity,
                ).fetchone()
                if row != document:
                    raise ValueError("Historical record differs from frozen evidence")
        if size != record["bytes"] or checksum.hexdigest() != record["sha256"]:
            raise ValueError("Historical snapshot bytes changed")
        n = db.execute(
            "SELECT count(*) FROM historical_records WHERE source_id=%s AND domain=%s", (source_id, domain)
        ).fetchone()[0]
        if n != record["count"] or count != record["count"]:
            raise ValueError("Historical row count differs from source")


def _require_unused_business_target(db, source, digest):
    # EMPTY permits the standalone remote ledger to operate. Check its rows while
    # holding the authority lock shared by those writers, before taking ownership.
    if source is not None or digest is not None or db.execute(
        """SELECT 1 WHERE EXISTS (SELECT 1 FROM tasks)
           OR EXISTS (SELECT 1 FROM remote_attempts)
           OR EXISTS (SELECT 1 FROM business_work)
           OR EXISTS (SELECT 1 FROM business_events)
           OR EXISTS (SELECT 1 FROM artifact_uploads)"""
    ).fetchone():
        raise RuntimeError("Use an unbound business database without existing remote work, queue history or uploads")


def import_snapshot(credential, vault):
    vault = ordinary_path(vault, strict=True)
    manifest = read_manifest(vault)
    verify_snapshot(vault, manifest)
    readback = verify_datasets(vault, manifest)
    with connect(credential) as db:
        require_schema(db)
        # No other importer, activation, or recovery can redefine this operation's source.
        db.execute("SELECT pg_advisory_lock(184923151,3)")
        with db.transaction():
            state, source, digest = db.execute(
                "SELECT state,source_id::text,snapshot_sha256 FROM domain_authority WHERE singleton FOR UPDATE"
            ).fetchone()
            if state == "EMPTY":
                _require_unused_business_target(db, source, digest)
                db.execute(
                    """UPDATE domain_authority SET state='IMPORTING',source_id=%s,snapshot_sha256=%s,
                    updated_at=clock_timestamp() WHERE singleton""",
                    (manifest["source_id"], manifest["sha256"]),
                )
            elif (source, digest) != (manifest["source_id"], manifest["sha256"]) or state not in {
                "IMPORTING",
                "VERIFIED",
            }:
                raise RuntimeError("The target is active, frozen, or belongs to another source")
        parts = 0
        retained = []
        for domain, record in manifest["databases"].items():
            with closing(snapshot_connection(vault / record["snapshot"])) as original:
                definitions, archived = domain_tables(original, db, "sim_" + domain, snapshot=record)
                retained.extend(f"{domain}.{name}" for name in archived)
                for table in definitions:
                    import_table(db, original, table, manifest["source_id"], record["tables"][table.name])
                    parts += 1
        with db.transaction():
            copy_files(db, vault, manifest)
            copy_history(db, vault, manifest)
            last = db.execute("SELECT max(fencing_token) FROM historical_attempts").fetchone()[0]
            if last is not None:
                db.execute(
                    "SELECT setval(pg_get_serial_sequence('sim_platform.remote_attempts','fencing_token'), %s, true)",
                    (last,),
                )
            verify_relations(db)
            readback.update(verify_documents(db))
            db.execute("UPDATE domain_authority SET state='VERIFIED',updated_at=clock_timestamp() WHERE singleton")
    return {
        "source_id": manifest["source_id"],
        "snapshot_sha256": manifest["sha256"],
        "verified_tables": parts,
        "retained_empty_tables": sorted(retained),
        "files": len(manifest["files"]),
        "readback": readback,
        "historical_rows": sum(row["count"] for _, _, row in entries(manifest)),
    }


def verify_relations(db):
    from psycopg import sql

    prefix = "sim_runs"
    families = ("libero", "maniskill", "simpler", "robotwin_serial", "robocasa_serial", "robodojo")
    for family in families:
        executes = sql.Identifier(prefix, family + "_executions")
        streams = sql.Identifier(prefix, family + "_stream_runs")
        states = sql.Identifier(prefix, family + "_attempt_state")
        keys = sql.Identifier(prefix, family + "_execution_keys")
        checks = (
            sql.SQL("SELECT 1 FROM {} s LEFT JOIN {} e ON s.execution_id=e.id WHERE e.id IS NULL").format(
                streams, executes
            ),
            sql.SQL("SELECT 1 FROM {} k LEFT JOIN {} e ON k.execution_id=e.id WHERE e.id IS NULL").format(
                keys, executes
            ),
            sql.SQL("SELECT 1 FROM {} a LEFT JOIN {} s ON a.run_id=s.run_id WHERE s.run_id IS NULL").format(
                states, streams
            ),
            sql.SQL(
                "SELECT 1 FROM {} s LEFT JOIN sim_runs.runs r ON r.id=s.run_id WHERE s.run_deleted=0 AND r.id IS NULL"
            ).format(streams),
        )
        for query in checks:
            if db.execute(query + sql.SQL(" LIMIT 1")).fetchone():
                raise ValueError("Broken historical execution/stream/attempt relationship in " + family)
    dangling = db.execute("""SELECT 1 FROM domain_documents j WHERE j.namespace='jobs' AND NOT EXISTS (
        SELECT 1 FROM domain_documents p WHERE p.namespace='plans' AND
        p.name=(convert_from(j.contents,'UTF8')::jsonb->>'plan_id') || '.json') LIMIT 1""").fetchone()
    if dangling:
        raise ValueError("Historical generation job refers to a missing plan")


def activate(credential, *, source_id=None, empty=False, scope="business", source=None, current_files=None, vault=None):
    # Hold both roots until transaction exit. A disconnect leaves durable selection markers.
    with ExitStack() as roots, connect(credential) as db, db.transaction():
        require_schema(db, scope=scope)
        db.execute("SELECT pg_advisory_xact_lock(184923151,3)")
        state, current, digest, instance = db.execute(
            "SELECT state,source_id::text,snapshot_sha256,instance_id::text FROM domain_authority WHERE singleton FOR UPDATE"
        ).fetchone()
        if empty:
            if any(v is not None for v in (source_id, source, current_files, vault)) or state != "EMPTY":
                raise RuntimeError("Only a new PostgreSQL domain database can be initialized empty")
            if scope == "business":
                _require_unused_business_target(db, current, digest)
        elif state != "VERIFIED" or not source_id or current != source_id:
            raise RuntimeError("Activation requires the verified source identity")
        else:
            artifacts = db.execute(
                "SELECT path,digest,bytes FROM historical_files WHERE source_id=%s AND kind='artifact'", (source_id,)
            )
            prepare_activation(roots, source, current_files, source_id, digest, instance, artifacts, vault=vault)
        db.execute("UPDATE domain_authority SET state='ACTIVE',updated_at=clock_timestamp() WHERE singleton")


def abort_before_activation(credential, source, vault, *, unimported=False):
    """Release the legacy writer only after its matching target can no longer activate."""
    from local_platform.persistence.freeze import MARKER, legacy_ownership, require_legacy_source

    source = ordinary_path(source, strict=True)
    manifest = read_manifest(ordinary_path(vault, strict=True))
    with legacy_ownership(source) as verify_ownership, connect(credential) as db:
        marker = source / MARKER
        selected = None
        with db.transaction():
            require_schema(db)
            db.execute("SELECT pg_advisory_xact_lock(184923151,3)")
            state, source_id, digest, instance = db.execute(
                "SELECT state,source_id::text,snapshot_sha256,instance_id::text FROM domain_authority WHERE singleton FOR UPDATE"
            ).fetchone()
            if unimported:
                if (state, source_id, digest) != ("EMPTY", None, None):
                    raise RuntimeError("An unimported snapshot requires an empty, unbound target")
                require_legacy_source(source)
                source_id = manifest["source_id"]
                selected = frozen_source(source, source_id, manifest["sha256"], instance)
                if not source_id or "target" in selected:
                    raise RuntimeError("An unimported snapshot cannot release a selected target")
                # No import to disable. Even another verified copy needs this exact source
                # marker and exclusive ownership to activate, including after a retry.
            else:
                if state not in {"IMPORTING", "VERIFIED", "ABORTED"} or (source_id, digest) != (
                    manifest["source_id"],
                    manifest["sha256"],
                ):
                    raise RuntimeError("Target has no matching pre-activation handoff to abort")
                if os.path.lexists(marker):
                    require_legacy_source(source)
                    selected = frozen_source(source, source_id, digest, instance)
                elif state != "ABORTED":
                    raise RuntimeError("The matching frozen source marker is missing")
            if selected is not None:
                identities = verify_frozen_databases(source, manifest)
                records = verify_frozen_records(source, manifest["files"])
            if not unimported and state != "ABORTED":
                db.execute("UPDATE domain_authority SET state='ABORTED',updated_at=clock_timestamp() WHERE singleton")
        # An interrupted abort can finish after the database is already ABORTED.
        # Never remove a different freeze, or allow SQLite to initialize a new empty store.
        if selected is not None:
            verify_ownership()
            require_legacy_source(source)
            # Reopen after commit. Unchanged file sizes or timestamps cannot prove that
            # committed WAL rows still match the snapshot. No large artifacts are read.
            if verify_frozen_databases(source, manifest) != identities:
                raise ValueError("Frozen SQLite source replaced during abort")
            if verify_frozen_records(source, manifest["files"]) != records:
                raise ValueError("Frozen source records replaced during abort")
            verify_ownership()
            if frozen_source(source, source_id, manifest["sha256"], instance) != selected:
                raise ValueError("Frozen source selection changed while aborting")
            os.unlink(MARKER, dir_fd=verify_ownership())
        os.fsync(verify_ownership())
    return {"source_id": source_id, "target_state": "EMPTY" if unimported else "ABORTED"}
