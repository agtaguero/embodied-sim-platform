"""A common recovery point for current domain rows, versioned tasks and retained files."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

from psycopg import sql
from psycopg.conninfo import make_conninfo

from local_platform.persistence.domain import DOMAIN_FILES
from local_platform.persistence.freeze import MARKER, legacy_ownership
from local_platform.persistence.postgres import connect, require_schema
from .files import hydrate, inventory, stream_digest
from .materialize import BINDING, binding, require_files, require_instance
from .object_recovery import frozen_revisions, verify_versions
from .snapshot import encoded, write_document

SCHEMAS = ("sim_platform", *("sim_" + name for name in DOMAIN_FILES))


@contextmanager
def tool_environment(db):
    """Give libpq the checked session's endpoint without putting credentials on argv or in env."""
    info = db.info
    options = info.get_parameters()
    # Expand service and environment defaults once. For multiple hosts retain the selected
    # address as well as its name, which is also needed for TLS hostname verification.
    for name in ("service", "servicefile", "hostaddr"):
        options.pop(name, None)
    options.update(dbname=info.dbname, user=info.user, host=info.host, port=str(info.port))
    if info.hostaddr:
        options["hostaddr"] = info.hostaddr
    if info.password:
        options["password"] = info.password
    if any("\n" in v or "\r" in v or v != v.rstrip() for v in options.values()):
        raise ValueError("Connection parameters cannot be represented exactly in a libpq service file")
    names = ("PATH", "HOME", "LANG", "LC_ALL", "LC_MESSAGES", "LD_LIBRARY_PATH", "PGPASSFILE",
             "PGSSLCERT", "PGSSLKEY", "PGSSLROOTCERT", "PGSSLCRL", "PGSSLCRLDIR", "PGSYSCONFDIR")
    env = {name: os.environ[name] for name in names if name in os.environ}
    with TemporaryDirectory(prefix="platform-pg-service-") as directory:
        path = Path(directory) / "service.conf"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write("[platform_recovery]\n")
            for name, value in options.items():
                stream.write(f"{name}={value}\n")
        yield dict(env, PGSERVICE="platform_recovery", PGSERVICEFILE=str(path))


def pg_tool(name):
    directory = os.environ.get("PG_BINDIR")
    return str(Path(directory) / name) if directory else name


def table_evidence(db):
    names = db.execute(
        """SELECT n.nspname,c.relname,array_agg(a.attname ORDER BY k.ord)
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_index p ON p.indrelid=c.oid AND p.indisprimary
        CROSS JOIN LATERAL unnest(p.indkey) WITH ORDINALITY AS k(num,ord)
        JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum=k.num
        WHERE n.nspname=ANY(%s) AND c.relkind='r' GROUP BY n.nspname,c.relname ORDER BY 1,2""",
        (list(SCHEMAS),),
    ).fetchall()
    tables = db.execute(
        "SELECT schemaname,tablename FROM pg_tables WHERE schemaname=ANY(%s)", (list(SCHEMAS),)
    ).fetchall()
    if {t[:2] for t in names} != set(tables):
        raise ValueError("A control table has no stable recovery key")
    report = {}
    for schema, table, primary_key in names:
        h = sha256()
        count = 0
        # Compare in bytewise order across servers with different locale defaults.
        keys = sql.SQL(",").join(sql.SQL('t.{}::text COLLATE "C"').format(sql.Identifier(key)) for key in primary_key)
        query = sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY {}").format(sql.Identifier(schema, table), keys)
        with db.cursor(name="recovery_table") as cursor:
            cursor.execute(query)
            for (document,) in cursor:
                raw = document.encode()
                h.update(len(raw).to_bytes(8, "big"))
                h.update(raw)
                count += 1
        report[schema + "." + table] = {"rows": count, "sha256": h.hexdigest()}
    return report


def sequence_evidence(db):
    report = {}
    sequences = db.execute(
        "SELECT schemaname,sequencename FROM pg_sequences WHERE schemaname=ANY(%s)", (list(SCHEMAS),)
    ).fetchall()
    for schema, name in sequences:
        value, called = db.execute(
            sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier(schema, name))
        ).fetchone()
        report[schema + "." + name] = {"last_value": value, "is_called": called}
    return report


def read_recovery(vault):
    report = json.loads((vault / "recovery.json").read_bytes())
    expected = report.pop("sha256")
    if report.get("schema") not in {"sim-platform-pg-backup.v1", "sim-platform-pg-backup.v2"} or sha256(encoded(report)).hexdigest() != expected:
        raise ValueError("Invalid recovery manifest")
    if report["schema"] == "sim-platform-pg-backup.v1":
        if report["tables"].get("sim_platform.artifact_revisions", {}).get("rows", 0):
            raise ValueError("A v1 recovery manifest cannot identify stored object versions")
    elif not isinstance(report.get("object_revisions"), list):
        raise ValueError("A v2 recovery manifest requires an explicit object revision catalogue")
    return report, expected


def require_frozen_identity(db, report, *, lock=False):
    query = "SELECT state,instance_id::text,source_id::text,snapshot_sha256 FROM domain_authority WHERE singleton"
    row = db.execute(query + (" FOR UPDATE" if lock else "")).fetchone()
    expected = ("FROZEN", report["instance_id"], report["source_id"], report["snapshot_sha256"])
    if row != expected:
        raise RuntimeError("Database differs from the frozen recovery point")


def check_database(db, report, *, lock=False):
    require_frozen_identity(db, report, lock=lock)
    if table_evidence(db) != report["tables"] or sequence_evidence(db) != report["sequences"]:
        raise RuntimeError("Database differs from the frozen recovery point")


def check_file_root(files, instance, source, digest):
    """Check both handoff markers under the file lock, without adopting or repairing the root."""
    require_instance(files, instance)
    if os.path.lexists(files / MARKER):
        raise ValueError("The PostgreSQL file root is frozen for legacy migration")
    if source is None and digest is None:
        if os.path.lexists(files / BINDING) or os.path.lexists(files / "platform.sqlite3"):
            raise ValueError("An empty PostgreSQL authority cannot adopt a legacy file root")
        return
    if not source or not digest:
        raise ValueError("Expected a complete migration source identity")
    require_files(files, {"source_id": source, "sha256": digest})


def check_catalogue(db, report):
    versions = frozen_revisions(db)
    if versions != report.get("object_revisions", []):
        raise ValueError("Recovery point does not cover every frozen object version")
    return versions


def backup(credential, current_files, destination, *, object_credential=None, recovery_object_credential=None):
    files = Path(current_files).resolve(strict=True)
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink() or files in destination.parents:
        raise ValueError("Backup requires a new destination outside the control data root")
    with legacy_ownership(files), TemporaryDirectory(dir=destination.parent, prefix=".pg-backup-") as staging:
        vault = Path(staging) / "vault"
        vault.mkdir(mode=0o700)
        with connect(credential) as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require_schema(db)
            state, instance, source, digest = db.execute(
                "SELECT state,instance_id::text,source_id::text,snapshot_sha256 FROM domain_authority WHERE singleton"
            ).fetchone()
            if state != "FROZEN":
                raise RuntimeError("Freeze the drained database before a joint recovery point")
            check_file_root(files, instance, source, digest)
            # Reject partial history before copying a large archive and its file tree.
            revisions = frozen_revisions(db)
            snapshot = db.execute("SELECT pg_export_snapshot()").fetchone()[0]
            dump_path = vault / "control.dump"
            options = [f"--schema={schema}" for schema in SCHEMAS]
            with tool_environment(db) as env:
                subprocess.run(
                    [
                        pg_tool("pg_dump"),
                        "--no-password",
                        "--format=custom",
                        "--no-owner",
                        "--no-privileges",
                        "--snapshot",
                        snapshot,
                        "--file",
                        str(dump_path),
                        *options,
                    ],
                    check=True,
                    env=env,
                )
            checksum, size = stream_digest(dump_path)
            report = {
                "schema": "sim-platform-pg-backup.v2",
                "instance_id": instance,
                "source_id": source,
                "snapshot_sha256": digest,
                "database": {"sha256": checksum, "bytes": size},
                "tables": table_evidence(db),
                "sequences": sequence_evidence(db),
                "files": inventory(files, vault),
                "object_revisions": revisions,
            }
        source_credential = object_credential or os.environ.get("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE")
        replica_checked = verify_versions(
            report["object_revisions"], source_credential, replica=recovery_object_credential
        )
        report["sha256"] = sha256(encoded(report)).hexdigest()
        write_document(vault / "recovery.json", report)
        vault.rename(destination)
    return {"sha256": report["sha256"], "tables": len(report["tables"]), "files": len(report["files"]),
            "object_revisions": len(report["object_revisions"]), "replica_checked": replica_checked}


def require_empty_target(db):
    occupied = db.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
        WHERE substr(n.nspname,1,3)<>'pg_' AND n.nspname<>'information_schema'
          AND c.relkind IN ('r','p','v','m','S','f') LIMIT 1""").fetchone()
    if occupied:
        raise RuntimeError("Restore requires a new empty target database")


def restore(credential, vault, destination, *, object_credential=None):
    vault = Path(vault).resolve(strict=True)
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink() or vault in destination.parents:
        raise ValueError("PostgreSQL recovery requires a new separate file root")
    report, expected = read_recovery(vault)
    dump = vault / "control.dump"
    size = report["database"]["bytes"]
    if type(size) is not int or size <= 0 or dump.lstat().st_size != size:
        raise ValueError("PostgreSQL backup bytes have changed")
    with (TemporaryDirectory(dir=destination.parent, prefix=".pg-restore-") as staging,
          connect(credential) as db, ExitStack() as scratch):
        # Fail cheaply before reading object bodies or copying the file vault. Keep the migration
        # lock out of that I/O, then recheck emptiness under the lock before writing to the database.
        present = db.execute("SELECT to_regclass('sim_platform.domain_authority')").fetchone()[0]
        archive = None
        if not present:
            require_empty_target(db)
            archive = scratch.enter_context(TemporaryFile(dir=staging))
        # Both commands consume the same private copy. The vault path can change
        # during object verification or file hydration and must not be reopened.
        if stream_digest(dump, archive) != (report["database"]["sha256"], size):
            raise ValueError("PostgreSQL backup bytes have changed")
        if present:
            require_frozen_identity(db, report)
        else:
            archive.flush()
            os.fsync(archive.fileno())
            archive.seek(0)
            tool = pg_tool("pg_restore")
            subprocess.run(
                [tool, "--list"], check=True, stdin=archive, stdout=subprocess.DEVNULL,
                env={key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ},
            )
        verify_versions(report.get("object_revisions", []), object_credential)
        files = Path(staging) / "files"
        files.mkdir(mode=0o700)
        hydrate(vault, files, (r for r in report["files"] if r["kind"] == "artifact"))
        db.execute("SELECT pg_advisory_lock(184923151,3)")
        if not present:
            require_empty_target(db)
            archive.seek(0)
            with tool_environment(db) as env:
                subprocess.run(
                    [
                        tool,
                        "--no-password",
                        "--single-transaction",
                        "--exit-on-error",
                        "--no-owner",
                        "--no-privileges",
                        "--dbname",
                        make_conninfo(service=env["PGSERVICE"]),
                    ],
                    stdin=archive,
                    env=env,
                    check=True,
                )
        # A retry after successful database commit is permitted only if every table still agrees.
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require_schema(db)
            check_database(db, report)
            instance = report["instance_id"]
            revisions = check_catalogue(db, report)
        if report["source_id"]:
            write_document(files / BINDING, binding({"source_id": report["source_id"], "sha256": report["snapshot_sha256"]}))
        write_document(
            files / "database-authority.json", {"schema": "sim-platform-database-root.v1", "instance_id": instance}
        )
        check_file_root(files, instance, report["source_id"], report["snapshot_sha256"])
        files.rename(destination)
    return {"state": "FROZEN", "sha256": expected, "tables": len(report["tables"]), "files": len(report["files"]),
            "object_revisions": len(revisions)}


def resume(credential, vault, files, *, clients=(), configurations=(), object_credential=None):
    """Resume only a verified joint restore after checking affected Kubernetes namespaces."""
    from .files import walk_sources

    vault = Path(vault).resolve(strict=True)
    files = Path(files).resolve(strict=True)
    report, expected = read_recovery(vault)
    instance = report["instance_id"]
    with legacy_ownership(files), connect(credential) as db:
        check_file_root(files, instance, report["source_id"], report["snapshot_sha256"])
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            require_schema(db)
            check_database(db, report)
            revisions = check_catalogue(db, report)
            namespaces = {row[0] for row in db.execute(
                "SELECT namespace FROM cluster_observations UNION SELECT DISTINCT namespace FROM remote_attempts "
                "UNION SELECT DISTINCT document::jsonb->>'namespace' FROM historical_attempts"
            )}
        verify_versions(revisions, object_credential)
        artifact_keys = {r["path"]: (r["sha256"], r["bytes"]) for r in report["files"] if r["kind"] == "artifact"}
        current_keys = {
            p.relative_to(files).as_posix(): stream_digest(p) for p, kind in walk_sources(files) if kind == "artifact"
        }
        if current_keys != artifact_keys:
            raise ValueError("Restored files differ from the common recovery point")
        from local_platform.cluster_execution.configuration import ClusterConfiguration
        from local_platform.cluster_execution.kubernetes import KubernetesClient

        configured = list(configurations)
        if not configured and os.environ.get("SIM_PLATFORM_CLUSTER_CONFIG"):
            configured.append(Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"]))
        with ExitStack() as stack:
            available = list(clients)
            for path in configured:
                config = ClusterConfiguration.load(Path(path))
                available.append(stack.enter_context(closing(KubernetesClient.from_configuration(config))))
            if os.environ.get("SIM_PLATFORM_EXECUTION_BACKEND") == "kubernetes" and not available:
                raise RuntimeError("Kubernetes recovery requires an authenticated whole-namespace readback")
            if namespaces - {c.namespace for c in available}:
                raise RuntimeError("Every historical Kubernetes namespace requires an authenticated live readback")
            for client in available:
                check_remote_reclamation(client)
        with db.transaction():
            check_database(db, report, lock=True)
            # Object and cluster readback can take time. Recheck the small
            # identity documents at the point of admission under both locks.
            check_file_root(files, instance, report["source_id"], report["snapshot_sha256"])
            db.execute("UPDATE domain_authority SET state='ACTIVE',updated_at=clock_timestamp() WHERE singleton")
    return {"state": "ACTIVE", "instance_id": instance, "recovery_sha256": expected, "object_revisions": len(revisions)}


def check_remote_reclamation(client):
    from local_platform.cluster_execution.models import JOB_FINALIZER, POD_FINALIZER

    # List the whole namespace so a missing label or orphan absent from the
    # backup does not silently authorize a replacement worker.
    for objects in (client.list_jobs(), client.list_pods()):
        for item in objects:
            meta = item["metadata"]
            if (
                "execution.sim-platform.io/attempt" in meta.get("labels", {})
                or "execution.sim-platform.io/request-sha256" in meta.get("annotations", {})
                or {JOB_FINALIZER, POD_FINALIZER}.intersection(meta.get("finalizers", ()))
                or re.fullmatch(r"sim-[0-9a-f]{32}(?:-[a-z0-9]+)?", meta["name"])
            ):
                raise RuntimeError("A managed Job or Pod still requires reconciliation before restored admission")
