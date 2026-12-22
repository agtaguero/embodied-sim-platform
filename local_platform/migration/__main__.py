"""Offline control data migration, selective activation, and checked recovery."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from local_platform.persistence.postgres import SCHEMA_SCOPES


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    inputs = commands.add_parser("reconcile-input-write", help="Resolve one reclaimed attempt's audited input POST")
    ledger = inputs.add_mutually_exclusive_group(required=True)
    ledger.add_argument("--sqlite-root", type=Path)
    ledger.add_argument("--credential-file", type=Path, help="PostgreSQL maintenance credential")
    inputs.add_argument("--cluster-config", type=Path, required=True)
    inputs.add_argument("--attempt-id", required=True)
    inputs.add_argument("--kind", choices=("Secret", "ConfigMap"), required=True)
    inputs.add_argument("--apply-audit", nargs=3, metavar=("REPORT", "SHA256", "EVIDENCE"),
                        help="Check the approved report digest and the original redacted site evidence")
    snapshot = commands.add_parser("snapshot", help="Freeze a drained legacy root and create its verified vault")
    snapshot.add_argument("--source-commit", help="Full source revision when known")
    snapshot.add_argument("--history-from", nargs=2, metavar=("VAULT", "SNAPSHOT_SHA256"),
                          help="Original snapshot for a restore-legacy root containing retired history")
    snapshot.add_argument("--source", type=Path, required=True)
    snapshot.add_argument("--vault", type=Path, required=True)
    load = commands.add_parser("import", help="Import and read back an isolated PostgreSQL target")
    load.add_argument("--credential-file", type=Path, required=True)
    load.add_argument("--vault", type=Path, required=True)
    files = commands.add_parser("hydrate", help="Restore original artifact bytes to a new bound file root")
    files.add_argument("--vault", type=Path, required=True)
    files.add_argument("--destination", type=Path, required=True)
    active = commands.add_parser("activate", help="Allow writes to a verified PostgreSQL authority")
    active.add_argument("--credential-file", type=Path, required=True)
    active.add_argument("--source", type=Path, help="Original frozen SQLite root for --source-id")
    active.add_argument("--vault", type=Path, help="Original migration vault for --source-id")
    active.add_argument("--current-files", type=Path, help="Selected hydrated root for --source-id")
    active.add_argument("--scope", choices=SCHEMA_SCOPES, default="business")
    choice = active.add_mutually_exclusive_group(required=True)
    choice.add_argument("--source-id")
    choice.add_argument("--empty", action="store_true", help="Initialize an explicitly new, empty database")
    freeze = commands.add_parser("freeze", help="Freeze a drained PostgreSQL target before recovery")
    freeze.add_argument("--current-files", required=True, type=Path)
    freeze.add_argument("--credential-file", type=Path, required=True)
    reverse = commands.add_parser("restore-legacy", help="Restore representable current state to a new SQLite root")
    reverse.add_argument("--credential-file", type=Path, required=True)
    reverse.add_argument("--vault", type=Path, required=True)
    reverse.add_argument("--current-files", type=Path, required=True)
    reverse.add_argument("--destination", type=Path, required=True)
    for operation, source in (("backup-postgres", "--current-files"), ("restore-postgres", "--vault")):
        sub = commands.add_parser(operation, help="Create or verify a frozen PostgreSQL and file recovery point")
        sub.add_argument("--credential-file", type=Path, required=True)
        sub.add_argument(source, type=Path, required=True)
        sub.add_argument("--destination", type=Path, required=True)
        sub.add_argument("--object-credential-file", type=Path, help="Versioned object service to verify")
        if operation == "backup-postgres":
            sub.add_argument("--recovery-object-credential-file", type=Path, help="Independently restored provider snapshot to verify")
        else:
            sub.add_argument("--recovery-sha256", help="Expected sha256 from the separately retained backup receipt")
    resume = commands.add_parser(
        "resume-postgres", help="Verify restored rows, files and affected namespaces before admission", allow_abbrev=False
    )
    resume.add_argument("--credential-file", required=True, type=Path)
    resume.add_argument("--vault", required=True, type=Path)
    resume.add_argument("--recovery-sha256", help="Expected sha256 from the separately retained backup receipt")
    resume.add_argument("--replace-storage-volume", nargs=3, metavar=("FROZEN_UUID", "LAYOUT", "LAYOUT_SHA256"),
                        help="Recover a guarded workstation on another volume with the same thresholds. "
                             "Requires --recovery-sha256 and a fresh heartbeat after activation.")
    resume.add_argument("--current-files", required=True, type=Path)
    resume.add_argument("--cluster-config", action="append", default=[], type=Path)
    resume.add_argument("--object-credential-file", type=Path)
    abort = commands.add_parser(
        "abort-before-activation", help="Disable an unactivated import and reopen its own frozen source"
    )
    abort.add_argument("--credential-file", required=True, type=Path)
    abort.add_argument("--vault", required=True, type=Path)
    abort.add_argument("--source", required=True, type=Path)
    abort.add_argument("--unimported", action="store_true", help="Require an empty target and no activation selection")
    args = parser.parse_args(argv)
    if args.operation == "reconcile-input-write":
        from .input_write import reconcile

        report = reconcile(args)
    elif args.operation == "snapshot":
        from .snapshot import capture

        manifest = capture(args.source, args.vault, source_commit=args.source_commit, history_from=args.history_from)
        report = {
            "source_id": manifest["source_id"],
            "snapshot_sha256": manifest["sha256"],
            "databases": len(manifest["databases"]),
            "files": len(manifest["files"]),
        }
        if "retained_history" in manifest:
            from .history import entries

            report["retained_history_rows"] = sum(
                row["count"] for source, _, row in entries(manifest) if source != manifest["source_id"]
            )
    elif args.operation == "hydrate":
        from .materialize import materialize

        report = materialize(args.vault, args.destination)
    elif args.operation == "import":
        from .importer import import_snapshot

        report = import_snapshot(args.credential_file, args.vault)
    elif args.operation == "activate":
        from .importer import activate

        if args.empty and (args.source or args.current_files or args.vault):
            parser.error("--empty cannot bind a migrated source, vault or file root")
        if not args.empty and not (args.source and args.current_files and args.vault):
            parser.error("--source-id requires --source, --vault and --current-files")
        activate(args.credential_file, source_id=args.source_id, empty=args.empty, scope=args.scope,
                 source=args.source, current_files=args.current_files, vault=args.vault)
        report = {"state": "ACTIVE", "source_id": args.source_id}
    elif args.operation == "freeze":
        from .reverse import freeze_target

        freeze_target(args.credential_file, args.current_files)
        report = {"state": "FROZEN"}
    elif args.operation == "abort-before-activation":
        from .importer import abort_before_activation

        report = abort_before_activation(args.credential_file, args.source, args.vault, unimported=args.unimported)
    elif args.operation == "resume-postgres":
        from .postgres_backup import resume

        report = resume(args.credential_file, args.vault, args.current_files, configurations=args.cluster_config,
                        object_credential=args.object_credential_file, recovery_sha256=args.recovery_sha256,
                        replace_storage_volume=args.replace_storage_volume)
    elif args.operation == "backup-postgres":
        from .postgres_backup import backup

        report = backup(args.credential_file, args.current_files, args.destination, object_credential=args.object_credential_file,
                        recovery_object_credential=args.recovery_object_credential_file)
    elif args.operation == "restore-postgres":
        from .postgres_backup import restore

        report = restore(args.credential_file, args.vault, args.destination, object_credential=args.object_credential_file,
                         recovery_sha256=args.recovery_sha256)
    else:
        from .reverse import reverse

        report = reverse(args.credential_file, args.vault, args.current_files, args.destination)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
