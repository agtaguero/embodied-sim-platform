"""Offline migration ownership shared with the platform application entry point."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from uuid import UUID, uuid4


MARKER = "migration-frozen.json"
FROZEN_SCHEMA = "sim-platform-frozen-source.v2"
OWNER = "domain-authority.lock"


def ordinary_path(path, *, strict=False):
    """Check the supplied path before a missing child can hide a linked ancestor."""
    path = Path(path).absolute()
    if path.resolve(strict=strict) != path or (not path.parent.is_dir() and path.parent.exists()):
        raise ValueError("Migration path is not ordinary; use real directories without links or parent traversal")
    return path


def ownership(root, *, exclusive):
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root / OWNER, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    handle = os.fdopen(fd, "r+b")
    try:
        fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        if not exclusive and os.path.lexists(root / MARKER):
            raise RuntimeError("This data root is frozen for migration")
    except BaseException:
        handle.close()
        raise
    return handle


@contextmanager
def legacy_ownership(root):
    root = ordinary_path(root)
    with ExitStack() as stack:
        owner = stack.enter_context(ownership(root, exclusive=True))
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        identity = os.fstat(directory)
        handles = {root / OWNER: owner}
        for name in (
            "execution-capacity.owner.lock",
            "cluster-attempts.owner.lock",
            "generation-batches/controller.lock",
        ):
            path = ordinary_path(root / name)
            if not path.parent.is_dir():
                continue
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            handle = stack.enter_context(os.fdopen(fd, "r+b"))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Legacy service or an inherited worker still owns the selected root") from exc
            handles[path] = handle

        def verify_ownership():
            """Return the borrowed root descriptor only while the path and all locks still match."""
            try:
                if os.path.samestat(identity, ordinary_path(root).lstat()) and all(
                    os.path.samestat(os.fstat(handle.fileno()), ordinary_path(path).lstat())
                    for path, handle in handles.items()
                ):
                    return directory
            except (FileNotFoundError, NotADirectoryError):
                pass
            raise ValueError("Migration root or ownership lock changed while held")

        verify_ownership()
        yield verify_ownership


def snapshot_connection(path):
    path = ordinary_path(path)
    sidecars = (path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))
    if not path.is_file() or any(sidecar.is_symlink() for sidecar in sidecars):
        raise ValueError("Expected an ordinary SQLite source")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


# Predicates apply to stored business states in both SQL backends. Clock time
# and vanishing controller processes alone never establish a terminal outcome.
DOMAIN_DRAIN = {
    "runs": (("runs", "status NOT IN ('succeeded','failed','cancelled')"),),
    "external_validations": (
        ("jobs", "json_extract(payload,'$.status') NOT IN ('PASSED','FAILED','CANCELLED','INTERRUPTED')"),
    ),
    "models": (("models", "json_extract(payload,'$.status')='VALIDATING'"),),
    "batches": (("batches", "json_extract(state,'$.status') IN ('RUNNING','CANCELLING')"),),
    "assets": (
        ("acquisition_operations", "json_extract(record,'$.status') IN ('QUEUED','RUNNING','CANCELLING')"),
        ("composition_operations", "json_extract(record,'$.status') IN ('QUEUED','RUNNING','PUBLISHING')"),
    ),
    "resources": (
        ("native_resource_trials", "json_extract(document,'$.status')='running'"),
        ("asset_inspections", "json_extract(document,'$.status')='running'"),
        ("asset_inspection_cleanup", "coalesce(json_extract(document,'$.status'),'')<>'completed'"),
        ("resource_byte_gc", "json_extract(document,'$.status')='executing'"),
    ),
}


def unclosed_files(root):
    pending = {}
    for directory, pattern, name, key, terminal in (
        (
            "generation/jobs",
            "*.json",
            "generation/jobs",
            "status",
            {"succeeded", "partial", "failed", "cancelled", "interrupted"},
        ),
        (
            "capture",
            "cap-*/session.json",
            "capture",
            "status",
            {"saved", "rejected", "cancelled", "expired", "failed", "interrupted"},
        ),
        ("external-session-owners", "*.json", "external-sessions", "state", {"CLOSED"}),
    ):
        folder = ordinary_path(root / directory)
        for path in folder.glob(pattern):
            if path.parent != folder:
                ordinary_path(path.parent)
            if path.is_symlink() or not path.is_file() or json.loads(path.read_bytes()).get(key) not in terminal:
                pending[name] = pending.get(name, 0) + 1
    return pending


def unclosed_work(root):
    from .domain import DOMAIN_FILES

    queries = {
        DOMAIN_FILES[domain]: [
            (table, f"SELECT count(*) FROM {table} WHERE {condition}") for table, condition in checks
        ]
        for domain, checks in DOMAIN_DRAIN.items()
    }
    queries.update(
        {
            "cluster-attempts.sqlite3": (
                (
                    "remote_attempts",
                    "SELECT count(*) FROM remote_attempts WHERE cleanup_complete=0 OR objects_cleaned=0",
                ),
            ),
            "execution-capacity.sqlite3": (
                ("capacity_owners", "SELECT count(*) FROM capacity_owners WHERE state='active'"),
                ("capacity_waiters", "SELECT count(*) FROM capacity_waiters"),
                (
                    "capacity_leases",
                    "SELECT count(*) FROM capacity_leases WHERE state IN ('active','releasing') OR cleanup_verified=0",
                ),
            ),
        }
    )
    pending = {}
    for filename, checks in queries.items():
        path = ordinary_path(root / filename)
        if not path.exists():
            continue
        with closing(snapshot_connection(path)) as db:
            for name, query in checks:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
                    count = db.execute(query).fetchone()[0]
                    if count:
                        pending[filename + "/" + name] = count
    pending.update(unclosed_files(root))
    return pending


def sync_directory(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def require_legacy_source(root):
    database = root / "platform.sqlite3"
    if database.is_symlink() or not database.is_file():
        raise ValueError("The selected source has no platform run database")
    require_sqlite_file_root(root)


def require_sqlite_file_root(root):
    if any(os.path.lexists(root / name) for name in (
        "migration-file-source.json", "migration-handoff.json", "database-authority.json"
    )):
        raise ValueError("Cannot use a PostgreSQL file root as a SQLite source")


def publish_owned(name, data, verify_owner, *, update_freeze=False):
    """Publish relative to the locked root, even if its mount path changes during the write."""
    if name not in {MARKER, "migration-handoff.json", "database-authority.json"} or update_freeze and name != MARKER:
        raise ValueError("Unexpected ownership marker")
    directory = verify_owner()
    temporary = f".{name}.{uuid4()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        verify_owner()
        if update_freeze:
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            temporary = None
        else:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    finally:
        if temporary is not None:
            os.unlink(temporary, dir_fd=directory)
    os.fsync(directory)


@contextmanager
def freeze_for_snapshot(root):
    """Exclude writers during capture, then persist the freeze only after vault publication."""
    require_legacy_source(root)
    with legacy_ownership(root) as verify_ownership:
        def verify_source():
            directory = verify_ownership()
            require_legacy_source(root)
            return directory

        require_legacy_source(root)
        if pending := unclosed_work(root):
            raise RuntimeError("Legacy work has not drained: " + json.dumps(pending, sort_keys=True))
        marker = root / MARKER
        if os.path.lexists(marker):
            if marker.is_symlink() or not marker.is_file():
                raise ValueError("Expected an ordinary freeze marker")
            raw = marker.read_bytes()
            previous = json.loads(raw)
            if (
                not isinstance(previous, dict) or previous.get("schema") != FROZEN_SCHEMA
                or set(previous) - {"schema", "source_id", "target"}
                or str(UUID(str(previous.get("source_id")))) != previous.get("source_id")
            ):
                raise ValueError("Unrecognized or legacy freeze marker requires offline authority reconciliation")
            yield previous
            verify_source()
            if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != raw:
                raise ValueError("Frozen source marker changed during snapshot verification")
            return

        value = {"schema": FROZEN_SCHEMA, "source_id": str(uuid4())}
        yield value
        # The vault is durable now. If ownership changed during the copy,
        # leave it unselected instead of freezing a replacement source.
        publish_owned(MARKER, json.dumps(value).encode(), verify_source)
        verify_source()


def claim_application_root(root):
    """Hold a shared lock until every writer and dispatcher on this root has closed."""
    from .domain import DOMAIN_FILES, selected_backend

    root = Path(root)
    handle = ownership(root, exclusive=False)
    try:
        file_binding = root / "migration-file-source.json"
        target_binding = root / "database-authority.json"
        if selected_backend() == "sqlite":
            if os.path.lexists(file_binding) or os.path.lexists(target_binding):
                raise RuntimeError("This file root belongs to a PostgreSQL authority")
            return handle

        from .postgres import connect, credential_path, require_schema

        with connect(credential_path()) as db:
            require_schema(db)
            state, instance, source, digest = db.execute(
                "SELECT state,instance_id::text,source_id::text,snapshot_sha256 FROM domain_authority WHERE singleton"
            ).fetchone()
        if state != "ACTIVE":
            raise RuntimeError("The PostgreSQL domain authority is not active")
        if source:
            expected = {"schema": "sim-platform-file-source.v1", "source_id": source, "snapshot_sha256": digest}
            if (
                file_binding.is_symlink()
                or not file_binding.is_file()
                or json.loads(file_binding.read_bytes()) != expected
            ):
                raise RuntimeError("Hydrate the checked file source before opening the migrated database")
            # A freshly hydrated copy has no post-cutover writes. Only explicit
            # activation or a joint restore can establish its instance binding.
            if target_binding.is_symlink() or not target_binding.is_file():
                raise RuntimeError("Missing migrated database authority binding on the selected file root")
        elif os.path.lexists(file_binding) or os.path.lexists(root / "platform.sqlite3"):
            raise RuntimeError("An empty PostgreSQL authority cannot adopt a legacy file root")
        expected = {"schema": "sim-platform-database-root.v1", "instance_id": instance}
        if not source and not os.path.lexists(target_binding):
            # A partial restore can lack the runs database and still contain
            # other SQLite domains or the evidence of an earlier handoff.
            prior = (
                *DOMAIN_FILES.values(), "migration-handoff.json", "migration-history-source.json", "migration-history"
            )
            if any(os.path.lexists(root / name) for name in prior):
                raise RuntimeError("An empty PostgreSQL authority cannot adopt a legacy file root")

            with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    json.dump(expected, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                    try:
                        os.link(temporary, target_binding)
                    except FileExistsError:
                        pass
                finally:
                    temporary.unlink(missing_ok=True)
        if (target_binding.is_symlink() or not target_binding.is_file()
                or json.loads(target_binding.read_bytes()) != expected):
            raise RuntimeError("Another PostgreSQL authority owns the selected file root")
    except BaseException:
        handle.close()
        raise
    return handle
