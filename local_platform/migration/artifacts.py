"""Import a frozen domain snapshot into immutable object revisions, retaining historical identities."""

from contextlib import closing
from pathlib import Path
import re

from local_platform.cluster_execution.artifacts import digest, ordinary, relative
from local_platform.cluster_execution.artifact_store.garbage import discard_upload
from local_platform.cluster_execution.artifact_store.storage import version_identity
from local_platform.migration.files import SourceChanged, measured_stream, object_path
from local_platform.migration.snapshot import read_manifest
from local_platform.cluster_execution.artifact_store.transfers import Transfers
from local_platform.cluster_execution.artifact_store.repository import parse_ref, artifact_ref


def _authority(db, manifest):
    row = db.execute("SELECT source_id,snapshot_sha256 FROM domain_authority WHERE singleton").fetchone()
    if not row or row["source_id"] != manifest["source_id"] or row["snapshot_sha256"] != manifest["sha256"]:
        raise ValueError("Artifact snapshot does not belong to this database's verified migration")


def snapshot_files(manifest):
    """Validate path and content identities without reading the payloads."""
    files = {}
    sizes = {}
    for item in manifest["files"]:
        name = relative(item["path"])
        checksum = item["sha256"]
        size = item["bytes"]
        if name in files:
            raise ValueError("Duplicate path in snapshot: " + name)
        if (not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum)
                or type(size) is not int or size < 0 or sizes.setdefault(checksum, size) != size):
            raise ValueError("Invalid object identity in snapshot: " + name)
        files[name] = item
    return files


# Historical paths are immutable. The current retained_domain_files view can
# intentionally point elsewhere after a later edit, deletion or dataset restore.
_BINDINGS = """
    SELECT f.path,f.digest,f.bytes,f.kind,h.legacy_path,h.project_id,h.artifact_id,
           h.revision,h.file_path,h.sha256 AS bound_digest,r.manifest,r.manifest_sha256,
           u.id AS upload_id,u.actor_id,u.request_key,u.provenance_kind,u.provenance,
           u.declared_bytes,u.file_count,b.path AS member,b.object_key,b.version_id,
           b.size_bytes,b.sha256
      FROM historical_files f FULL JOIN historical_artifact_refs h
        ON (f.source_id,f.path)=(h.source_id,h.legacy_path)
      LEFT JOIN artifact_revisions r
        ON (r.project_id,r.artifact_id,r.revision)=(h.project_id,h.artifact_id,h.revision)
      LEFT JOIN artifact_uploads u ON u.id=r.upload_id AND u.state='COMMITTED'
        AND (u.project_id,u.artifact_id,u.artifact_revision)=(r.project_id,r.artifact_id,r.revision)
      LEFT JOIN artifact_upload_files b ON b.upload_id=u.id
     WHERE COALESCE(f.source_id,h.source_id)=%s"""


def _versions(rows, manifest, project):
    remaining = snapshot_files(manifest)
    versions = {}
    bindings = {}
    metadata = {"source_id": manifest["source_id"], "snapshot_sha256": manifest["sha256"]}
    for row in rows:
        name = row["path"]
        item = remaining.pop(name, None)
        if not item or row["legacy_path"] != name:
            raise ValueError("Missing, extra or repeated historical mapping: " + str(name or row["legacy_path"]))
        checksum, size = item["sha256"], item["bytes"]
        if ((row["digest"], row["bytes"], row["kind"]) != (checksum, size, item["kind"])
                or (row["project_id"], row["file_path"], row["bound_digest"]) != (project, "content", checksum)
                or (row["member"], row["sha256"], row["size_bytes"]) != ("content", checksum, size)
                or (row["provenance_kind"], row["actor_id"], row["provenance"]) != ("IMPORT", "domain-import", metadata)
                or row["request_key"] != "legacy:" + manifest["source_id"] + ":" + checksum
                or row["declared_bytes"] != size or row["file_count"] != 1 or not row["object_key"]):
            raise ValueError("Historical mapping differs from the frozen import: " + name)
        key, version = row["object_key"], version_identity(row["version_id"])
        expected = {
            "schema_version": 1, "artifact_id": row["artifact_id"], "revision": row["revision"],
            "project_id": project, "provenance_kind": "IMPORT",
            "provenance": {**metadata, "actor_id": "domain-import", "upload_session": row["upload_id"]},
            "files": [{"path": "content", "object_key": key, "version_id": version, "size_bytes": size, "sha256": checksum}],
        }
        if expected != row["manifest"] or digest(expected) != row["manifest_sha256"]:
            raise ValueError("Historical manifest differs from its sealed version: " + name)
        identity = (size, checksum, row["manifest_sha256"])
        if versions.setdefault((key, version), identity) != identity:
            raise ValueError("Conflicting identities for one historical version")
        bindings[name] = row["manifest_sha256"]
    if remaining:
        raise ValueError("Historical file was not imported: " + next(iter(remaining)))
    return versions, digest(bindings)


def verify_frozen_imports(db, imports):
    """Check the original immutable path mapping inside the frozen database transaction."""
    from local_platform.cluster_execution.ledger.postgres_attempts import ledger_rows

    if not imports:
        if db.execute("SELECT 1 FROM historical_artifact_refs LIMIT 1").fetchone():
            raise ValueError("Historical references have no committed import")
        return  # Legacy-only authorities have no imported object revisions.
    source, checksum = db.execute(
        "SELECT source_id::text,snapshot_sha256 FROM domain_authority WHERE singleton"
    ).fetchone()
    if not source or not checksum or len(imports) != 1 or db.execute(
        "SELECT 1 FROM historical_artifact_refs WHERE source_id<>%s LIMIT 1", (source,)
    ).fetchone():
        raise ValueError("Historical imports do not belong to a single migrated authority")
    project, = imports
    entries = db.execute("SELECT path,digest,bytes,kind FROM historical_files WHERE source_id=%s", (source,))
    manifest = {
        "source_id": source, "sha256": checksum,
        "files": ({"path": path, "sha256": sha, "bytes": size, "kind": kind} for path, sha, size, kind in entries),
    }
    with db.cursor(name="frozen_historical_bindings", row_factory=ledger_rows) as rows:
        rows.execute(_BINDINGS, (source,))
        versions, _ = _versions(rows, manifest, project)
    if {identity[2] for identity in versions.values()} != imports[project]:
        raise ValueError("Historical imports have missing or unreferenced object revisions")


def verify_snapshot(store, vault, *, project="default", versions_only=False):
    """Check the frozen path inventory and exact provider versions without using the local object cache."""
    manifest = read_manifest(Path(vault))
    with store._transaction(read=True):
        store.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _authority(store.db, manifest)
        rows = store.db.execute(_BINDINGS, (manifest["source_id"],))
        versions, bindings = _versions(rows, manifest, project)
    # Do not hold a database snapshot or transaction across network I/O.
    for (key, version), (size, checksum, _) in versions.items():
        if versions_only:
            store.objects.confirm_version(key, version, size)
        else:
            store.objects.exact(key, version, size, checksum)
    unique_bytes = sum(size for size, _, _ in versions.values())
    return {
        "schema_version": 1, "source_id": manifest["source_id"], "snapshot_sha256": manifest["sha256"],
        "project_id": project, "bindings_sha256": bindings, "mode": "versions-only" if versions_only else "full",
        "files": len(manifest["files"]), "bytes": sum(row["bytes"] for row in manifest["files"]),
        "versions": len(versions), "unique_bytes": unique_bytes, "content_bytes_read": 0 if versions_only else unique_bytes,
    }


def _import_object(store, project, vault, manifest, row):
    checksum = row["sha256"]
    path = object_path(vault, checksum).relative_to(vault).as_posix()
    actor = "domain-import"
    upload = None
    try:
        with measured_stream(ordinary(vault, path)) as (stream, identity):
            if identity != (checksum, row["bytes"]):
                raise ValueError("Snapshot content differs from its frozen inventory")
            session = store.open_upload(
                project, actor, "legacy:" + manifest["source_id"] + ":" + checksum,
                [{"path": "content", "size_bytes": row["bytes"], "sha256": checksum}],
                provenance_kind="IMPORT",
                metadata={"source_id": manifest["source_id"], "snapshot_sha256": manifest["sha256"]},
            )
            if session["state"] == "COMMITTED":
                return session
            upload = session["upload_id"]
            stream.seek(0)
            Transfers(store, controller=True).put_stream(upload, project, actor, "content", stream)
    except SourceChanged:
        # Completed parts or a version binding would otherwise survive and poison every retry.
        # Only this open import can be retired. Keep ordinary I/O interruptions resumable.
        if upload is not None:
            discard_upload(store, upload, project, actor)
        raise
    try:
        return store.seal(upload, project, actor)
    except ValueError:
        # Immutable version/size/checksum validation failed. Interruptions (including
        # VersionReadUnavailable) and database conflicts leave the upload available.
        discard_upload(store, upload, project, actor)
        raise


def import_snapshot(store, vault, *, project="default"):
    vault = Path(vault)
    manifest = read_manifest(vault)
    source = manifest["source_id"]
    with store._transaction(read=True):
        _authority(store.db, manifest)
    count = size = 0
    imported = {}
    for name, row in snapshot_files(manifest).items():
        checksum = row["sha256"]
        if checksum not in imported:
            receipt = _import_object(store, project, vault, manifest, row)
            imported[checksum] = parse_ref(receipt["ref"], project)
        artifact, revision = imported[checksum]
        with store._transaction():
            store.db.execute(
                """INSERT INTO historical_artifact_refs(source_id,legacy_path,project_id,artifact_id,
                revision,sha256,file_path) VALUES(%s,%s,%s,%s,%s,%s,'content') ON CONFLICT DO NOTHING""",
                (source, name, project, artifact, revision, row["sha256"]),
            )
            fixed = store.db.execute(
                """SELECT project_id,artifact_id,revision,sha256,file_path FROM historical_artifact_refs
                WHERE source_id=%s AND legacy_path=%s""",
                (source, name),
            ).fetchone()
            if (fixed["project_id"], fixed["artifact_id"], fixed["revision"], fixed["sha256"], fixed["file_path"]) != (
                project, artifact, revision, checksum, "content"
            ):
                raise ValueError("A historical path is already bound to a different immutable revision")
        count += 1
        size += row["bytes"]
    return {
        "schema_version": 1,
        "source_id": source,
        "snapshot_sha256": manifest["sha256"],
        "files": count,
        "bytes": size,
    }


def historical_reference(store, project, source_id, path):
    with store._transaction(read=True):
        row = store.db.execute(
            """SELECT * FROM historical_artifact_refs WHERE project_id=%s AND source_id=%s
            AND legacy_path=%s""",
            (project, source_id, relative(path)),
        ).fetchone()
    if not row:
        raise KeyError("Historical artifact mapping does not exist")
    return {
        "ref": artifact_ref(project, row["artifact_id"], row["revision"]),
        "file": row["file_path"],
        "sha256": row["sha256"],
    }


def main():
    import argparse
    import os
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from local_platform.cluster_execution.artifact_store.api import configured_artifacts
    from local_platform.cluster_execution.artifact_store.garbage import collect_garbage, retire_diagnostic
    from uuid import UUID
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("import-snapshot").add_argument("vault", type=Path)
    check = commands.add_parser("verify-snapshot", help="Read back immutable historical bindings and object versions")
    check.add_argument("vault", type=Path)
    check.add_argument("--versions-only", action="store_true", help="Check exact version IDs and sizes without reading bodies")
    commands.add_parser("collect-garbage").add_argument("--upload-id", type=UUID)
    diagnostic = commands.add_parser("retire-diagnostic", help="Review or retire one reclaimed worker failure")
    diagnostic.add_argument("--project", required=True)
    diagnostic.add_argument("--attempt", required=True)
    diagnostic.add_argument("--manifest-sha256", help="Queue the reviewed manifest for exact-version collection")
    commands.add_parser("retire-generation-input", help="Remove a retired, unused expanded input from the project PVC").add_argument("key")
    args = parser.parse_args()
    with closing(
        PostgresAttemptStore(
            Path(os.environ["SIM_PLATFORM_DATA"]), database=PostgresAttemptDatabase(args.credential_file, None)
        )
    ) as ledger:
        if args.command == "retire-generation-input":
            from local_platform.cluster_execution.configuration import ClusterConfiguration
            from local_platform.cluster_execution.generation_release import retire_cache
            from local_platform.generation_control.capabilities import declared_recipe
            config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
            print(json.dumps(retire_cache(ledger, config, args.key, lookup_recipe=declared_recipe)))
            return
        store = configured_artifacts(ledger)
        if store is None:
            parser.error("A versioned object-store credential file is required")
        with closing(store.objects):
            if args.command == "collect-garbage":
                result = collect_garbage(store,upload_id=args.upload_id)
            elif args.command == "retire-diagnostic":
                result = retire_diagnostic(store,args.project,args.attempt,expected_manifest=args.manifest_sha256)
            elif args.command == "verify-snapshot":
                result = verify_snapshot(store, args.vault, versions_only=args.versions_only)
            else:
                result = import_snapshot(store, args.vault)
            print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
