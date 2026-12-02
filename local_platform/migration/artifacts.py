"""Import a frozen domain snapshot into immutable object revisions, retaining historical identities."""

from contextlib import closing
from pathlib import Path

from local_platform.cluster_execution.artifacts import relative
from local_platform.migration.files import object_path, stream_digest
from local_platform.migration.snapshot import read_manifest
from local_platform.cluster_execution.artifact_store.materialize import import_files
from local_platform.cluster_execution.artifact_store.repository import parse_ref, artifact_ref


def import_snapshot(store, vault, *, project="default"):
    vault = Path(vault)
    manifest = read_manifest(vault)
    source = manifest["source_id"]
    with store._transaction(read=True):
        authority = store.db.execute(
            "SELECT source_id,snapshot_sha256 FROM domain_authority WHERE singleton"
        ).fetchone()
        if authority["source_id"] != source or authority["snapshot_sha256"] != manifest["sha256"]:
            raise ValueError("Artifact snapshot does not belong to this database's verified migration")
    count = size = 0
    for row in manifest["files"]:
        name = relative(row["path"])
        blob = object_path(vault, row["sha256"])
        if stream_digest(blob) != (row["sha256"], row["bytes"]):
            raise ValueError("Snapshot content differs from its frozen inventory")
        key = "legacy:" + source + ":" + row["sha256"]
        receipt = import_files(
            store,
            project,
            "domain-import",
            key,
            {"content": blob},
            metadata={"source_id": source, "snapshot_sha256": manifest["sha256"]},
        )
        artifact, revision = parse_ref(receipt["ref"], project)
        with store._transaction():
            store.db.execute(
                """INSERT INTO historical_artifact_refs(source_id,legacy_path,project_id,artifact_id,
                revision,sha256,file_path) VALUES(%s,%s,%s,%s,%s,%s,'content') ON CONFLICT DO NOTHING""",
                (source, name, project, artifact, revision, row["sha256"]),
            )
            fixed = store.db.execute(
                """SELECT project_id,artifact_id,revision,sha256 FROM historical_artifact_refs
                WHERE source_id=%s AND legacy_path=%s""",
                (source, name),
            ).fetchone()
            if (fixed["project_id"], fixed["artifact_id"], fixed["revision"], fixed["sha256"]) != (
                project,
                artifact,
                revision,
                row["sha256"],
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
            else:
                result = import_snapshot(store, args.vault)
            print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
