"""Reconstruct a separately named legacy data root from a frozen, representable PostgreSQL state."""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from psycopg import sql

from local_platform.persistence.domain import DOMAIN_FILES
from local_platform.persistence.freeze import DOMAIN_DRAIN, legacy_ownership, ordinary_path, snapshot_connection, unclosed_work
from local_platform.persistence.postgres import connect, require_schema
from . import files as transfer
from .files import file_stamp, generation_document
from .history import preserve
from .materialize import check_file_root, require_files
from .object_recovery import require_recoverable_inventory
from .snapshot import read_manifest, verify_resource_files, verify_snapshot
from .tables import domain_tables, measure, measure_target, quote, verify_retained_tables


def require_idle_controller(db):
    if db.execute("SELECT 1 FROM controller_leases WHERE holder IS NOT NULL AND expires_at>clock_timestamp()").fetchone():
        raise RuntimeError("Stop the elected orchestrator before freezing the drained authority")


def freeze_target(credential, files):
    files = ordinary_path(files, strict=True)
    with legacy_ownership(files) as verify_ownership, connect(credential) as db, db.transaction():
        require_schema(db)
        # Avoid queueing an exclusive authority lock behind an active controller.
        require_idle_controller(db)
        state, instance, source, digest = db.execute(
            "SELECT state,instance_id::text,source_id::text,snapshot_sha256 "
            "FROM domain_authority WHERE singleton FOR UPDATE"
        ).fetchone()
        if state not in {"ACTIVE", "FROZEN"}:
            raise RuntimeError("Only an active domain authority can be frozen")
        require_idle_controller(db)
        check_file_root(files, instance, source, digest)
        if unclosed_work(files):
            raise RuntimeError("The active control file root still contains unreclaimed work")
        for domain, checks in DOMAIN_DRAIN.items():
            db.execute(sql.SQL("SET LOCAL search_path TO {},sim_platform").format(sql.Identifier("sim_" + domain)))
            for table, condition in checks:
                if db.execute(
                    sql.SQL("SELECT 1 FROM {} WHERE ").format(sql.Identifier(table)) + sql.SQL(condition + " LIMIT 1")
                ).fetchone():
                    raise RuntimeError(f"Drain {domain}.{table} before freezing the domain authority")
        db.execute("SET LOCAL search_path TO sim_platform")
        checks = (
            "SELECT 1 FROM remote_attempts WHERE cleanup_complete=0 OR objects_cleaned=0 LIMIT 1",
            "SELECT 1 FROM input_reservations LIMIT 1",
            "SELECT 1 FROM business_work WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED') LIMIT 1",
            "SELECT 1 FROM tasks WHERE status NOT IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED') LIMIT 1",
            "SELECT 1 FROM domain_documents WHERE namespace='jobs' AND "
            "convert_from(contents,'UTF8')::json->>'status' NOT IN ('succeeded','partial','failed','cancelled','interrupted') LIMIT 1",
        )
        if any(db.execute(query).fetchone() for query in checks):
            raise RuntimeError("Drain or reconcile all pending executions before recovery")
        # Once frozen, a sealed import can no longer register any missing path bindings.
        require_recoverable_inventory(db)
        verify_ownership()
        check_file_root(files, instance, source, digest)
        db.execute("UPDATE domain_authority SET state='FROZEN',updated_at=clock_timestamp() WHERE singleton AND state='ACTIVE'")


def restore_table(db, target, table, *, deleted_runs):
    names = [k for k, _ in table.columns]
    lookup = " AND ".join(quote(k) + "=?" for k in table.primary_key)
    select = "SELECT " + ",".join(map(quote, names)) + " FROM " + quote(table.name) + " WHERE " + lookup
    key_positions = [names.index(k) for k in table.primary_key]
    # Use the target's temporary btree so recovery memory is bounded by the cursor fetch size.
    key_columns = ",".join(map(quote, table.primary_key))
    target.execute(
        "CREATE TEMP TABLE reversing_keys (" + key_columns + ", PRIMARY KEY (" + key_columns + ")) WITHOUT ROWID"
    )
    remember = "INSERT INTO reversing_keys VALUES (" + ",".join("?" for _ in table.primary_key) + ")"
    with db.cursor(name="reverse_domain_rows") as rows:
        rows.execute(table.target_query())
        for record in rows:
            vals = tuple(record[: len(names)])
            key = tuple(vals[i] for i in key_positions)
            target.execute(remember, key)
            old = target.execute(select, key).fetchone()
            if old is None:
                fields = names + (["rowid"] if table.ordinal else [])
                query = (
                    "INSERT INTO "
                    + quote(table.name)
                    + " ("
                    + ",".join(map(quote, fields))
                    + ") VALUES ("
                    + ",".join("?" for _ in fields)
                    + ")"
                )
                target.execute(query, record)
            else:
                changed = [(name, dst) for name, src, dst in zip(names, old, vals) if src != dst]
                if changed:
                    assignments = ",".join(quote(name) + "=?" for name, _ in changed)
                    target.execute(
                        "UPDATE " + quote(table.name) + " SET " + assignments + " WHERE " + lookup,
                        (*[v for _, v in changed], *key),
                    )
    matches = " AND ".join(
        "k." + quote(column) + "=" + quote(table.name) + "." + quote(column) for column in table.primary_key
    )
    delete = "DELETE FROM " + quote(table.name) + " WHERE NOT EXISTS (SELECT 1 FROM reversing_keys k WHERE " + matches + ")"
    if table.identity == "sim_runs.runs":
        # A run deletion removes its row but leaves the immutable import bindings.
        # Only rows actually removed from this template establish a deletion.
        deleted_runs.update(key for key, in target.execute(delete + " RETURNING id"))
    else:
        target.execute(delete)
    target.execute("DROP TABLE reversing_keys")


def require_template_tables(db, domain, represented):
    schema = "sim_" + domain
    existing = db.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=%s", (schema,)).fetchall()
    for (name,) in existing:
        if name not in represented and db.execute(
            sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(schema, name))
        ).fetchone():
            raise ValueError(f"A new populated domain table has no verified legacy template: {domain}.{name}")


def _retained_paths(db, manifest, deletions, deleted_runs):
    """Resolve publication and deletion evidence before copying any controller files."""
    # Each original job receipt is immutable even before object import. Recipe
    # indexes and records from later jobs still follow the current file root.
    records = "generation/native-validation-records/"
    retained = {row["path"]: (row["sha256"], row["bytes"]) for row in manifest["files"]
                if row["path"].startswith(records) and row["path"].endswith(".json")}
    # A model manifest is evidence only when captured beside an actual proof.
    # A later qualification has its own attempt directory, not a new revision of the original.
    folders = {row["path"].rsplit("/", 1)[0] for row in manifest["files"]
               if re.fullmatch(r"models/[^/]+/(?:qualifications/[^/]+/)?cluster-qualification\.json", row["path"])}
    proofs = {folder + "/" + name for folder in folders for name in ("manifest.json", "cluster-qualification.json")}
    immutable = ("runs/", "generation/outputs/", "resources/blobs/")
    originals = {row["path"]: (row["sha256"], row["bytes"]) for row in manifest["files"]
                 if row["path"].startswith(immutable) or row["path"] in proofs}
    withdrawn = set()
    for path, digest, size, original in db.execute(
        """SELECT h.legacy_path, r.sha256, r.size_bytes,
                  (r.artifact_id,r.revision,r.file_path,r.sha256)=(h.artifact_id,h.revision,h.file_path,h.sha256)
           FROM historical_artifact_refs h
           LEFT JOIN retained_domain_files r ON r.project_id=h.project_id AND r.path=h.legacy_path
           WHERE h.source_id=%s AND (starts_with(h.legacy_path,'datasets/')
              OR starts_with(h.legacy_path,'generation/exports/export-') OR h.legacy_path LIKE %s
              OR h.legacy_path LIKE %s OR h.legacy_path LIKE %s OR starts_with(h.legacy_path,'resources/blobs/')
              OR starts_with(h.legacy_path,'models/'))""",
        (manifest["source_id"], records + "%.json", "runs/%/%", "generation/outputs/%/%"),
    ):
        if path.startswith("models/") and path not in proofs:
            continue
        if path.startswith(immutable) or path in proofs:
            if path.startswith("runs/") and (run := path.split("/", 2)[1]) in deleted_runs:
                withdrawn.add(("runs", run))
                continue
            if not original or originals.get(path) != (digest, size):
                raise ValueError("Invalid retained artifact binding: " + path)
        if path.startswith(records) and (not original or path not in retained):
            raise ValueError("Invalid retained native validation binding: " + path)
        # For datasets and training exports, use the current published binding.
        dataset = path.split("/", 2)[1] if path.startswith("datasets/") else None
        if digest is None and dataset in deletions:
            # Published deletion withdraws the reference but leaves cached bytes behind.
            withdrawn.add(("datasets", dataset))
            continue
        if digest is None or retained.setdefault(path, (digest, size)) != (digest, size):
            raise ValueError("Invalid retained artifact: " + path)
    return retained, withdrawn


def _current_artifacts(root, withdrawn):
    for path, kind in transfer.walk_sources(root):
        if kind != "artifact":
            # Generation documents are supplied by the frozen database.
            continue
        relative = path.relative_to(root)
        if relative.parts[:2] not in withdrawn:
            yield path, relative.as_posix()


def _stage_artifacts(current, scratch, retained, withdrawn):
    """Write one independent copy directly into the unpublished recovery tree."""
    originals, copies, expected = {}, {}, {}
    for source, key in _current_artifacts(current, withdrawn):
        target = ordinary_path(scratch / key)
        target.parent.mkdir(parents=True, exist_ok=True)
        originals[key] = file_stamp(source.lstat())
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            identity = transfer.stream_digest(source, output)
            if key in retained and retained.pop(key) != identity:
                raise ValueError("Controller files differ from a retained artifact: " + key)
            output.flush()
            os.fsync(fd)
            written = file_stamp(os.fstat(fd))
        copies[key] = written
        expected[key] = identity
    if retained:
        raise ValueError("Missing retained artifact: " + min(retained))
    return originals, copies, expected


def reverse(credential, vault, current_files, destination):
    vault = ordinary_path(vault, strict=True)
    manifest = read_manifest(vault)
    destination = Path(destination).absolute()
    current_files = ordinary_path(current_files, strict=True)
    require_files(current_files, manifest)
    if (
        destination.resolve() != destination
        or destination.exists()
        or destination.is_symlink()
        or vault in destination.parents
        or destination == current_files
        or current_files in destination.parents
    ):
        raise ValueError("Reverse migration requires a separate new destination")
    with legacy_ownership(current_files) as verify_ownership, connect(credential) as db, db.transaction():
        require_schema(db)
        state, instance, source, digest = db.execute(
            "SELECT state,instance_id::text,source_id::text,snapshot_sha256 "
            "FROM domain_authority WHERE singleton FOR UPDATE"
        ).fetchone()
        if state != "FROZEN" or source != manifest["source_id"] or digest != manifest["sha256"]:
            raise RuntimeError("Reverse migration requires this snapshot's frozen PostgreSQL authority")
        # Two roots can be hydrated from the same vault. Only an activated
        # instance can supply post-cutover files and intentional deletions.
        check_file_root(current_files, instance, source, digest)
        if db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
            raise ValueError("Versioned task history requires PostgreSQL restore; legacy SQLite cannot represent it")
        if db.execute("SELECT 1 FROM remote_attempts LIMIT 1").fetchone():
            raise ValueError("New attempt history requires PostgreSQL restore; legacy SQLite cannot represent it")
        if db.execute("""SELECT 1 FROM artifact_uploads u WHERE NOT EXISTS (
            SELECT 1 FROM historical_artifact_refs h WHERE (h.project_id,h.artifact_id,h.revision)=
            (u.project_id,u.artifact_id,u.artifact_revision)) LIMIT 1""").fetchone():
            raise ValueError("New object artifact history requires restoring PostgreSQL and its exact object versions")
        # A queued request can expire or be cancelled before it has a worker task.
        if db.execute(
            "SELECT 1 WHERE EXISTS (SELECT 1 FROM business_work) OR EXISTS (SELECT 1 FROM business_events)"
        ).fetchone():
            raise ValueError("New business queue history requires PostgreSQL restore; legacy SQLite cannot represent it")
        verify_snapshot(vault, manifest)
        tmp = Path(tempfile.mkdtemp(dir=destination.parent, prefix=".domain-restore-"))
        try:
            count = 0
            retained = []
            deleted_runs = set()
            for domain, relative in DOMAIN_FILES.items():
                input_record = manifest["databases"].get(domain)
                if input_record is None:
                    require_template_tables(db, domain, set())
                    continue
                path = tmp / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with (
                    closing(snapshot_connection(vault / input_record["snapshot"])) as base,
                    closing(sqlite3.connect(path)) as target,
                ):
                    base.backup(target)
                    tables, archived = domain_tables(target, db, "sim_" + domain, snapshot=input_record)
                    retained.extend(f"{domain}.{name}" for name in archived)
                    require_template_tables(db, domain, {table.name for table in tables})
                    target.execute("PRAGMA foreign_keys=ON")
                    with target:
                        target.execute("BEGIN IMMEDIATE")
                        target.execute("PRAGMA defer_foreign_keys=ON")
                        for table in tables:
                            restore_table(db, target, table, deleted_runs=deleted_runs)
                        if target.execute("PRAGMA foreign_key_check").fetchone():
                            raise ValueError("Reverse migration broke a foreign key in " + domain)
                        for table in tables:
                            if measure(target.execute(table.source_query())) != measure_target(db, table):
                                raise ValueError("Reverse readback differs for " + table.identity)
                        verify_retained_tables(target, archived)
                        count += len(tables)
            deletions = set()
            for namespace, name, data, document_digest in db.execute(
                "SELECT namespace,name,contents,sha256 FROM domain_documents"
            ):
                key = Path("generation") / (name if namespace == "generation" else Path(namespace) / name)
                if not generation_document(key) or sha256(data).hexdigest() != document_digest:
                    raise ValueError("Invalid current generation document")
                if namespace == "dataset-deletions":
                    receipt = json.loads(data)
                    if isinstance(receipt, dict) and receipt.get("status") == "deleted":
                        deletions.add(name.removesuffix(".json"))
                path = tmp / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            retained_paths, withdrawn = _retained_paths(db, manifest, deletions, deleted_runs)
            originals, copies, expected = _stage_artifacts(current_files, tmp, retained_paths, withdrawn)
            if "resources" in manifest["databases"]:
                # The frozen target may have checked uploads acquired after the snapshot.
                # Match its restored rows to the bytes already measured during staging.
                with closing(snapshot_connection(tmp / DOMAIN_FILES["resources"])) as resources:
                    verify_resource_files(resources, (
                        {"path": key, "sha256": digest, "bytes": size, "kind": "artifact"}
                        for key, (digest, size) in expected.items() if key.startswith("resources/blobs/")
                    ))
            historical = preserve(vault, tmp, manifest)
            # Read each copy once, after the last writer. A same-tick rewrite may leave
            # both its length and timestamps unchanged even if its contents differ.
            for key, identity in expected.items():
                if transfer.stream_digest(ordinary_path(tmp / key, strict=True)) != identity:
                    raise ValueError("Reverse migration copy failed readback: " + key)
            transfer.recheck_files(_current_artifacts(current_files, withdrawn), originals)
            transfer.recheck_files(_current_artifacts(tmp, set()), copies)
            verify_ownership()
            check_file_root(current_files, instance, source, digest)
            transfer.publish_new(tmp, destination)
        except BaseException:
            shutil.rmtree(tmp)
            raise
    return {
        "verified_tables": count,
        "retained_empty_tables": sorted(retained),
        "source_id": source,
        "historical_evidence_retained": historical,
    }
