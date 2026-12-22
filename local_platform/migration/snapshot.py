"""Capture a drained local platform into a new content-verified migration vault."""

from __future__ import annotations

from contextlib import closing, contextmanager
import fcntl
from functools import partial
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
import tempfile

from local_platform.version import VERSION
from local_platform.persistence.domain import DOMAIN_FILES, has_table
from local_platform.persistence.freeze import freeze_for_snapshot, ordinary_path, snapshot_connection, sync_directory
from . import history as archive
from . import files, native_episodes
from .files import object_path, publish_new, recheck_inventory, stream_digest, verify_frozen_records
from .history import HISTORY
from .tables import SQLITE_TABLES, DomainTable, measure, quote


ORDINALS = {
    "models": {"models"},
    "model_registry": {"families", "versions", "validations"},
    "external_validations": {"jobs"},
    "assets": {"acquisition_operations"},
    "resources": {"versions", "native_resource_trials"},
}
LOCAL_ONLY = {"worker_token", "pid", "supervisor_pid", "worker_pid", "process_id"}
inventory = partial(files.inventory, sources=native_episodes.sources)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def write_document(path, value, *, exclusive=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(encoded(value))
            stream.flush()
            os.fsync(stream.fileno())
            if exclusive:
                publish_new(tmp, path)
            else:
                tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def read_manifest(vault):
    body = json.loads(ordinary_path(vault / "snapshot.json").read_bytes())
    expected = body.pop("sha256", None) if isinstance(body, dict) else None
    if (not expected or body.get("schema") not in (archive.LEGACY, archive.RETAINED)
            or sha256(encoded(body)).hexdigest() != expected):
        raise ValueError("Invalid migration manifest digest")
    if body["schema"] == archive.RETAINED or {"retained_history", "history_parent"}.intersection(body):
        list(archive.entries(body))
    return {**body, "sha256": expected}


def _database_tables(db, domain):
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Inconsistent SQLite snapshot: " + domain)
    tables = {}
    for name, _ in db.execute(SQLITE_TABLES + " ORDER BY rowid"):
        cols = db.execute("PRAGMA table_info(" + quote(name) + ")").fetchall()
        keys = tuple(row[1] for row in sorted((c for c in cols if c[5]), key=lambda c: c[5]))
        if not keys:
            raise ValueError("No stable domain key: " + domain + "." + name)
        table = DomainTable(
            "sim_" + domain, name, tuple((r[1], r[2]) for r in cols), keys, name in ORDINALS.get(domain, ())
        )
        tables[name] = measure(db.execute(table.source_query()))
    return tables


def database_snapshot(root, vault, domain, relative):
    folder = vault / "databases"
    folder.mkdir(mode=0o700, exist_ok=True)
    output = folder / (domain + ".sqlite3")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temporary:
        tmp = Path(temporary.name)
    try:
        with closing(snapshot_connection(root / relative)) as source, closing(sqlite3.connect(tmp)) as backup:
            source.backup(backup)
            tables = _database_tables(backup, domain)
        with tmp.open("rb") as stream:
            os.fsync(stream.fileno())
        digest, size = stream_digest(tmp)
        tmp.replace(output)
        return {
            "source": relative,
            "snapshot": "databases/" + output.name,
            "sha256": digest,
            "bytes": size,
            "tables": tables,
        }
    finally:
        tmp.unlink(missing_ok=True)


def _verify_resource_files(vault, manifest):
    resources = manifest["databases"].get("resources")
    if resources is None:
        return
    # The backup contains the committed WAL rows. Never open sidecars in the vault.
    path = ordinary_path(vault / resources["snapshot"], strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        verify_resource_files(db, manifest["files"])


def verify_resource_files(db, files):
    checked = ()
    if has_table(db, "resource_file_checks"):
        checked = db.execute(
            """SELECT id,document FROM versions v WHERE EXISTS (
                SELECT 1 FROM resource_file_checks c WHERE c.version_id=v.id
                AND json_extract(c.document,'$.integrity')='passed')"""
        )
    verify_resource_inventory(files, checked)


def verify_resource_inventory(files, checked):
    """Bind successful integrity checks to measured paths without rereading the payloads."""
    blobs = {}
    for row in files:
        match = re.fullmatch(r"resources/blobs/([0-9a-f]{64})", row["path"])
        if not match:
            continue
        digest = match[1]
        if row["kind"] != "artifact" or row["sha256"] != digest or digest in blobs:
            raise ValueError("Resource content differs from its storage identity: " + row["path"])
        blobs[digest] = row["bytes"]

    # Declarations can predate upload and GC reservations predate publication.
    # Any successful integrity check proves all files existed for this fixed
    # version, even when format inspection or a later check failed.
    for version, document in checked:
        declarations = json.loads(document)["data"].get("files")
        if not declarations:
            raise ValueError("Missing checked resource declarations for " + version)
        for item in declarations:
            digest, size = item["sha256"], item["size_bytes"]
            if type(size) is not int or blobs.get(digest) != size:
                raise ValueError(
                    f"Missing or resized upload for {version}: resources/blobs/{digest}. "
                    "Include the original resource volume at resources/blobs before retrying."
                )


def _history_lines(db):
    for name, _ in db.execute(SQLITE_TABLES + " ORDER BY name"):
        columns = db.execute("PRAGMA table_info(" + quote(name) + ")").fetchall()
        names = [c[1] for c in columns if c[1] not in LOCAL_ONLY]
        keys = [c[1] for c in sorted((col for col in columns if col[5]), key=lambda col: col[5])]
        if not keys or not set(keys) <= set(names):
            raise ValueError("Historical collection has no portable key: " + name)
        query = (
            "SELECT " + ",".join(map(quote, names)) + " FROM " + quote(name)
            + " ORDER BY " + ",".join(map(quote, keys))
        )
        for row in db.execute(query):
            document = dict(zip(names, row))
            key = [document[k] for k in keys]
            yield encoded({"collection": name, "key": key, "document": document}) + b"\n"


def historical_snapshot(root, vault, domain, relative):
    path = vault / (domain + "-history.jsonl")
    count = 0
    with (
        closing(snapshot_connection(root / relative)) as db,
        tempfile.NamedTemporaryFile(dir=vault, delete=False) as stream,
    ):
        tmp = Path(stream.name)
        try:
            for line in _history_lines(db):
                stream.write(line)
                count += 1
            stream.flush()
            os.fsync(stream.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    digest, size = stream_digest(path)
    return {"source": relative, "snapshot": path.name, "bytes": size, "sha256": digest, "count": count}


def _database_identity(path):
    try:
        info = ordinary_path(path).lstat()
    except FileNotFoundError as exc:
        raise ValueError("Missing frozen SQLite database: " + path.name) from exc
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError("Expected a nonempty frozen SQLite database: " + path.name)
    if info.st_nlink != 1:
        raise ValueError("Cannot reopen a hard-linked SQLite database for writes: " + path.name)
    return info.st_dev, info.st_ino


def _database_inventory(root):
    """Only registered SQLite paths, including domains created or removed during capture."""
    paths = [ordinary_path(root / name) for group in (DOMAIN_FILES, HISTORY) for name in group.values()]
    identities = {path: _database_identity(path) for path in paths if path.exists()}
    if root / DOMAIN_FILES["runs"] not in identities:
        raise ValueError("Missing SQLite run database")
    return identities


def _history_matches(db, record):
    checksum, size, count = sha256(), 0, 0
    for line in _history_lines(db):
        checksum.update(line)
        size += len(line)
        count += 1
    return (checksum.hexdigest(), size, count) == (record["sha256"], record["bytes"], record["count"])


def verify_frozen_databases(root, manifest):
    """Check the original databases under legacy ownership, including committed WAL rows."""
    if "runs" not in manifest["databases"]:
        raise ValueError("The frozen source has no run database in its snapshot")
    identities = {}
    # retained_history is already archived JSONL, never an active SQLite ledger.
    for group, paths in (("databases", DOMAIN_FILES), ("history", HISTORY)):
        for domain, record in manifest[group].items():
            if domain not in paths or record["source"] != paths[domain]:
                raise ValueError("Unrecognized frozen SQLite source: " + domain)
            path = root / paths[domain]
            identities[path] = _database_identity(path)
            try:
                with closing(snapshot_connection(path)) as db:
                    if group == "databases":
                        matches = _database_tables(db, domain) == record["tables"]
                    else:
                        matches = _history_matches(db, record)
            except sqlite3.DatabaseError as exc:
                raise ValueError("Unreadable frozen SQLite database: " + domain) from exc
            if not matches:
                raise ValueError("Frozen source differs from the snapshot: " + domain)
    if _database_inventory(root) != identities:
        raise ValueError("Frozen SQLite source replaced during readback")
    return identities


def verify_frozen_state(root, manifest):
    """Check mutable source state after the slow transfer, including committed WAL entries."""
    verify_frozen_records(root, manifest["files"])
    return verify_frozen_databases(root, manifest)


@contextmanager
def private_vault(root, path):
    vault = ordinary_path(path)
    if vault == root or root in vault.parents or vault in root.parents:
        raise ValueError("A separate, private migration destination is required")
    vault.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(vault, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("The migration vault must be accessible only to its owner")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seal = vault / "snapshot.json"
        if os.path.lexists(seal):
            if seal.is_symlink() or not seal.is_file():
                raise ValueError("Expected an ordinary migration manifest")
        elif any(vault.iterdir()):
            raise ValueError("Use a new empty migration vault and retain the incomplete destination")
        yield vault
    finally:
        os.close(fd)


def capture(root, vault, *, source_commit=None, history_from=None):
    if source_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("Source revision must be a full Git SHA")
    root = ordinary_path(root, strict=True)
    with private_vault(root, vault) as destination, freeze_for_snapshot(root) as frozen:
        source_id = frozen["source_id"]
        prior = archive.select(root, history_from)
        if (destination / "snapshot.json").is_file():
            manifest = read_manifest(destination)
            if manifest.get("history_parent") != archive.parent(prior):
                raise ValueError("The recorded history source differs from the supplied snapshot")
            if manifest["source_id"] != source_id:
                raise ValueError("The vault belongs to a different frozen source")
            if source_commit is not None and manifest.get("source_commit") != source_commit:
                raise ValueError("The recorded source revision differs from the supplied revision")
            if "target" in frozen and (
                not isinstance(frozen["target"], dict)
                or frozen["target"].get("snapshot_sha256") != manifest["sha256"]
            ):
                raise ValueError("The selected target was bound to a different snapshot")
            verify_snapshot(destination, manifest)
            verify_frozen_state(root, manifest)
            sync_directory(root)
            return manifest
        if "target" in frozen:
            raise ValueError("A selected target requires its original snapshot")
        return _publish_snapshot(root, destination, source_id, source_commit, prior)


def _publish_snapshot(root, destination, source_id, source_commit, prior):
    with tempfile.TemporaryDirectory(dir=destination, prefix=".capture-") as staging:
        vault = Path(staging)
        # A new snapshot must retain a viable abort path. Recheck the registered database
        # identities and small records after the potentially slow transfer of application data.
        databases = _database_inventory(root)
        domains = {
            d: database_snapshot(root, vault, d, path)
            for d, path in DOMAIN_FILES.items() if root / path in databases
        }
        history = {
            d: historical_snapshot(root, vault, d, path)
            for d, path in HISTORY.items() if root / path in databases
        }
        records, captured = inventory(root, vault)
        owners = {}
        if "runs" in domains:
            path = vault / domains["runs"]["snapshot"]
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                for key, document in native_episodes.archives(root, db, records, owners):
                    data = encoded(document)
                    checksum = sha256(data).hexdigest()
                    target = object_path(vault, checksum)
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if not target.exists():
                        write_document(target, document, exclusive=True)
                    elif stream_digest(target) != (checksum, len(data)):
                        raise ValueError("Conflicting archived episode object")
                    records.append({"path": key, "kind": "artifact", "sha256": checksum, "bytes": len(data)})
            records.sort(key=lambda row: row["path"])
        value = {
            "schema": archive.LEGACY,
            "source_id": source_id,
            "source_commit": source_commit,
            "tool_version": VERSION,
            "sqlite_version": sqlite3.sqlite_version,
            "databases": domains,
            "history": history,
            "files": records,
        }
        _verify_resource_files(vault, value)
        if prior is not None:
            value.update(schema=archive.RETAINED, history_parent=archive.parent(prior),
                         retained_history=archive.carry(root, vault, prior))
            list(archive.entries(value))
        if databases != verify_frozen_state(root, value):
            raise ValueError("Registered SQLite databases changed during snapshot")
        value["sha256"] = sha256(encoded(value)).hexdigest()
        write_document(vault / "snapshot.json", value)
        # File bytes were synced during capture. Persist the directory entries
        # bottom up and publish the manifest last, while both locks are held.
        if value["files"]:
            for directory in {object_path(vault, row["sha256"]).parent for row in value["files"]}:
                sync_directory(directory)
            sync_directory(vault / "objects")
        sync_directory(vault / "databases")
        sync_directory(vault)
        recheck_inventory(root, captured, sources=native_episodes.sources)
        files.recheck_files(((root / key, key) for key in owners), owners)
        for item in list(vault.iterdir()):
            if item.name != "snapshot.json":
                publish_new(item, destination / item.name)
        sync_directory(destination)
        publish_new(vault / "snapshot.json", destination / "snapshot.json")
        sync_directory(destination)
        sync_directory(destination.parent)
        return value


def verify_snapshot(vault, manifest, *, stage_artifacts=None):
    """Check the frozen inputs. An optional fresh scratch root receives verified artifact copies."""
    from .files import hydrate

    vault = ordinary_path(vault)
    if stage_artifacts is not None:
        stage_artifacts = ordinary_path(stage_artifacts)
        if vault in stage_artifacts.parents:
            raise ValueError("Use a separate staging directory outside the migration vault")
    for domain, record in manifest["databases"].items():
        if domain not in DOMAIN_FILES or record["snapshot"] != "databases/" + domain + ".sqlite3":
            raise ValueError("Unrecognized snapshot database")
        if stream_digest(ordinary_path(vault / record["snapshot"])) != (record["sha256"], record["bytes"]):
            raise ValueError("Sealed SQLite snapshot bytes changed: " + domain)
    _verify_resource_files(vault, manifest)
    for _, _, record in archive.entries(manifest):
        if stream_digest(vault / record["snapshot"]) != (record["sha256"], record["bytes"]):
            raise ValueError("Historical snapshot bytes changed")
    sizes, checked, copies = {}, set(), []
    for record in manifest["files"]:
        checksum, size = record["sha256"], record["bytes"]
        path = object_path(vault, checksum)
        if type(size) is not int or size < 0 or sizes.setdefault(checksum, size) != size:
            raise ValueError("Inconsistent snapshot object size: " + record["path"])
        if stage_artifacts is not None and record["kind"] == "artifact":
            # Fail early on missing or truncated payloads before expanding the rest of the vault.
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise ValueError("Snapshot object changed before restore: " + record["path"])
            copies.append(record)
        elif checksum not in checked:
            if stream_digest(path) != (checksum, size):
                raise ValueError("Snapshot object bytes changed: " + record["path"])
            checked.add(checksum)
    if stage_artifacts is not None:
        # hydrate verifies the stream of every new copy, including aliases of the same object.
        stage_artifacts.mkdir(mode=0o700)
        stamps = {}
        hydrate(vault, stage_artifacts, copies, stamps=stamps)
        return stamps
