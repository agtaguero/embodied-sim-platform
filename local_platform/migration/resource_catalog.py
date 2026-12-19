"""Merge a frozen resource catalogue and its declared files into an object-backed authority."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from psycopg import sql

from local_platform.cluster_execution.artifacts import file_identity, ordinary
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.materialize import ImportSource
from local_platform.resources.models import VersionRecord
from local_platform.resources.service import content, digest, reference, references
from .tables import SQLITE_TABLES, measure, quote, source_tables


# The target reads immutable object bindings. Local cache ownership and scan
# cursors describe the original filesystem and stay in the operator's backup.
CACHE_TABLES = {"resource_byte_objects", "resource_byte_scan_cursor", "resource_byte_gc"}
CATALOG_TABLES = (
    "resources",
    "versions",
    "resource_references",
    "resource_external_references",
    "resource_file_checks",
    "asset_inspections",
    "asset_inspection_geometry",
    "asset_inspection_cleanup",
    "native_resource_instances",
    "native_resource_trials",
    "composed_task_instances",
    "resource_deletions",
)


def inventory(source, root):
    records = {}
    blobs = {}
    for resource_id, version_id, revision, document in source.execute(
        "SELECT resource_id,id,revision,document FROM versions"
    ):
        record = json.loads(document)
        VersionRecord.model_validate(record)
        if (record["resource_id"], record["version_id"], record["revision"]) != (
            resource_id,
            version_id,
            revision,
        ) or digest(content(record)) != record["content_sha256"]:
            raise ValueError(f"Immutable resource identity differs for {version_id}")
        records[version_id] = record
        for item in record["data"].get("files", []):
            if blobs.setdefault(item["sha256"], item["size_bytes"]) != item["size_bytes"]:
                raise ValueError("A declared digest has conflicting sizes")
    expected = set()
    for version_id, record in records.items():
        for path, dependency in references(record):
            target = records.get(dependency["version_id"])
            if target is None or reference(target) != dependency:
                raise ValueError(f"Incomplete resource dependency for {version_id}")
            expected.add((version_id, dependency["version_id"], path))
    if set(source.execute("SELECT source_id,target_id,path FROM resource_references")) != expected:
        raise ValueError("Resource graph differs from its version declarations")
    for kind, owner, version in source.execute(
        "SELECT owner_kind,owner_id,target_id FROM resource_external_references"
    ):
        if kind in {"asset_inspection", "composed_task_trial"}:
            row = source.execute("SELECT version_id FROM asset_inspections WHERE id=?", (owner,)).fetchone()
            if row != (version,):
                raise ValueError("Retained inspection ownership differs from its source")
        elif kind == "resource_trial":
            row = source.execute("SELECT document FROM native_resource_trials WHERE id=?", (owner,)).fetchone()
            if row is None or json.loads(row[0])["instance"] != reference(records[version]):
                raise ValueError("Retained native trial ownership differs from its source")
        else:
            raise ValueError(f"Owner {kind} needs its originating domain in a joint migration")
    verified = {}
    for checksum, size in blobs.items():
        item = ImportSource(ordinary(root, "blobs/" + checksum))
        if item.identity != {"sha256": checksum, "size_bytes": size}:
            raise ValueError(f"Resource file content differs from its frozen declaration: {checksum}")
        verified[checksum] = item
    return verified


def merge_rows(source, target, table):
    columns = [name for name, _ in table.columns]
    names = sql.SQL(",").join(map(sql.Identifier, columns))
    where = sql.SQL(" AND ").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in table.primary_key)
    insert = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
        table.target, names, sql.SQL(",").join(sql.Placeholder() for _ in columns)
    )
    read = sql.SQL("SELECT {} FROM {} WHERE {}").format(names, table.target, where)
    query = "SELECT " + ",".join(map(quote, columns)) + " FROM " + quote(table.name) + " ORDER BY rowid"
    inserted = retained = 0
    for row in source.execute(query):
        changed = target.execute(insert, row).rowcount
        keys = [row[columns.index(k)] for k in table.primary_key]
        fixed = target.execute(read, keys).fetchone()
        if fixed is None or tuple(fixed[k] for k in columns) != tuple(row):
            raise ValueError(f"Existing {table.identity} identity differs from the frozen catalogue")
        inserted += changed
        retained += 1 - changed
    return {"inserted": inserted, "unchanged": retained}


@contextmanager
def source_write_window(live_database, database, definitions, expected):
    if live_database is None:
        yield
        return
    live = Path(live_database).absolute()
    if live.resolve(strict=True) != live or not live.is_file() or live.samefile(database):
        raise ValueError("Select the original resource database separately from its offline backup")
    with closing(sqlite3.connect(live.as_uri() + "?mode=rw", uri=True, timeout=0)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            names = {name for name, _ in writer.execute(SQLITE_TABLES)}
            if names != set(definitions):
                raise ValueError("Live resource schema changed after the offline snapshot")
            for name, digest in expected.items():
                if measure(writer.execute(definitions[name].source_query())) != digest:
                    raise ValueError(f"Live resource rows changed after the offline snapshot: {name}")
            yield
        finally:
            writer.rollback()


def import_catalog(root, expected_sha256, schema_db, store, destination, *, inspect_only=False, live_database=None):
    root = Path(root).absolute()
    if root.resolve(strict=True) != root:
        raise ValueError("Use the real path of the offline recovery point")
    database = ordinary(root, "resources.sqlite3")
    if any(Path(str(database) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Provide an offline database backup without a live journal")
    if file_identity(database)["sha256"] != expected_sha256:
        raise ValueError("Resource database differs from the selected recovery point")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        definitions = {t.name: t for t in source_tables(source, schema_db, "sim_resources")}
        if set(definitions) - CACHE_TABLES - set(CATALOG_TABLES) or not {
            "resources",
            "versions",
            "resource_references",
        } <= set(definitions):
            raise ValueError("Unexpected resource catalogue schema")
        if "asset_inspection_cleanup" in definitions and any(
            json.loads(doc)["status"] != "completed"
            for (doc,) in source.execute("SELECT document FROM asset_inspection_cleanup")
        ):
            raise ValueError("Source inspection staging must be drained before migration")
        if "asset_inspections" in definitions and any(
            json.loads(doc)["status"] in {"queued", "running"}
            for (doc,) in source.execute("SELECT document FROM asset_inspections")
        ):
            raise ValueError("Source resource inspections must finish before migration")
        if "native_resource_trials" in definitions and any(
            json.loads(doc)["status"] in {"queued", "running"}
            for (doc,) in source.execute("SELECT document FROM native_resource_trials")
        ):
            raise ValueError("Source resource trials must finish before migration")
        blobs = inventory(source, root)
        report = {
            "source_sha256": expected_sha256,
            "files": len(blobs),
            "bytes": sum(item.identity["size_bytes"] for item in blobs.values()),
            "records": {
                name: source.execute("SELECT COUNT(*) FROM " + quote(name)).fetchone()[0] for name in definitions
            },
        }
        if inspect_only:
            return report
        expected = {
            name: measure(source.execute(table.source_query()))
            for name, table in definitions.items() if live_database is not None and name in CATALOG_TABLES
        }
        bindings = DomainFiles(store, destination)
        exact = {}
        for checksum, item in sorted(blobs.items()):
            size = item.identity["size_bytes"]
            ref = bindings.stage_blob(item, checksum, size)
            (member,) = store.resolve("default", ref)["files"]
            if (member["path"], member["sha256"], member["size_bytes"]) != ("content", checksum, size):
                raise ValueError("Published revision differs from the resource declaration")
            store.objects.exact(member["object_key"], member["version_id"], size, checksum)
            exact[checksum] = {
                "ref": ref,
                "object_key": member["object_key"],
                "version_id": member["version_id"],
                "size_bytes": size,
            }
        if file_identity(database)["sha256"] != expected_sha256:
            raise ValueError("Source recovery point changed during object staging")
        with source_write_window(live_database, database, definitions, expected), store._transaction():
            # Writers of this domain use the same transaction lock as SQLite BEGIN IMMEDIATE.
            if live_database is None:
                store.db.execute("SELECT pg_advisory_xact_lock(hashtextextended('resources', 943))")
            elif not store.db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('resources', 943)) AS idle").fetchone()["idle"]:
                raise RuntimeError("The destination resource writer is active; retry the verified cutover")
            report["tables"] = {
                name: merge_rows(source, store.db, definitions[name]) for name in CATALOG_TABLES if name in definitions
            }
            for checksum, item in exact.items():
                bindings.bind(bindings.root / "resources" / "blobs" / checksum, item["ref"], "content", checksum)
        report["bindings"] = exact
        return report


def grant_catalog_importer(credential, role):
    """Scoped grants for the offline importer; service roles retain their independent contracts."""
    from local_platform.persistence.postgres import connect, require_schema

    principal = sql.Identifier(role)
    tables = sql.SQL(",").join(sql.Identifier("sim_resources", name) for name in CATALOG_TABLES)
    with connect(credential) as db, db.transaction():
        require_schema(db)
        db.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(tables, principal))
        for privilege in (
            "USAGE ON SCHEMA sim_platform,sim_resources",
            "SELECT ON ALL TABLES IN SCHEMA sim_resources",
            "USAGE ON ALL SEQUENCES IN SCHEMA sim_resources",
            "SELECT ON schema_migrations,domain_authority,retained_domain_files",
            "UPDATE(singleton) ON domain_authority",
            "SELECT(task_id,attempt_id,artifact_upload_id) ON publications",
            "SELECT,INSERT ON artifact_series,artifact_uploads,artifact_upload_files,artifact_upload_parts,artifact_revisions",
            "UPDATE(last_revision) ON artifact_series",
            "UPDATE(state) ON artifact_uploads",
            "UPDATE(multipart_state,multipart_id,version_id) ON artifact_upload_files",
            "EXECUTE ON FUNCTION bind_domain_artifact(text,text,uuid,bigint,text,text,uuid,bigint)",
        ):
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(principal))


def main():
    import argparse
    from local_platform.cluster_execution.artifact_store.api import configured_artifacts
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from local_platform.persistence.postgres import connect

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--cache-root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--live-database", type=Path, help="Recheck the original SQLite rows under a short writer lock at cutover")
    args = parser.parse_args()
    with connect(args.credential_file) as schema:
        if args.apply:
            with closing(
                PostgresAttemptStore(args.cache_root, database=PostgresAttemptDatabase(args.credential_file, None))
            ) as ledger:
                store = configured_artifacts(ledger)
                if store is None:
                    parser.error("A versioned object-store credential is required to apply a catalogue")
                with closing(store.objects):
                    result = import_catalog(args.source, args.sha256, schema, store, args.cache_root, live_database=args.live_database)
        else:
            result = import_catalog(args.source, args.sha256, schema, None, args.cache_root, inspect_only=True)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
