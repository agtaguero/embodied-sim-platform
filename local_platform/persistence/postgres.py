"""Versioned PostgreSQL schema and control-plane connection configuration."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
from pathlib import Path
from threading import Lock

MIGRATIONS = Path(__file__).with_name("migrations")
IDENTITY_MIGRATIONS = Path(__file__).with_name("identity_migrations")
IDENTITY_BASE_VERSION = 23
SCHEMA_SCOPES = ("business", "identity")
_application_connections = ContextVar("application_connections", default=None)


@contextmanager
def application_connections(stack):
    """Return construction-time sessions to their application lifetime, including startup failure."""
    sessions = []
    token = _application_connections.set((stack, sessions))
    try:
        yield sessions
    finally:
        _application_connections.reset(token)



def credential_path():
    path = os.environ.get("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE")
    return Path(path) if path else None


class Sessions:
    """Reuse idle autocommit connections within one database/application lifetime."""

    def __init__(self, credential, *, term=None):
        self.credential, self.term = credential, term
        self._lock, self._idle, self._closed = Lock(), [], False
        owner = _application_connections.get()
        if owner is not None:
            owner[0].callback(self.close)

    @contextmanager
    def borrow(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("Database sessions are closed")
            db = self._idle.pop() if self._idle else None
        from psycopg import OperationalError
        if db is not None and not db.closed:
            try:
                db.execute("SELECT 1")
            except OperationalError:
                db.close()
        if db is None or db.closed:
            db = connect(self.credential, controller_term=self.term, managed=False)
        try:
            yield db
        finally:
            with self._lock:
                if self._closed or db.closed or len(self._idle) >= 4:
                    db.close()
                else:
                    self._idle.append(db)

    @contextmanager
    def keyed(self, key, namespace):
        from psycopg import OperationalError
        from fastapi import HTTPException

        @contextmanager
        def lock_operation():
            try:
                yield
            except OperationalError as exc:
                raise HTTPException(503, "提交锁连接中断，请使用原幂等键重试",
                                    headers={"Retry-After": "2"}) from exc

        with ExitStack() as stack:
            with lock_operation():
                db = stack.enter_context(self.borrow())
                db.execute("SELECT pg_advisory_lock(hashtextextended(%s,%s))", (key, namespace))

            def check():
                with lock_operation():
                    db.execute("SELECT 1")

            try:
                yield check
            finally:
                if not db.closed:
                    try:
                        db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,%s))", (key, namespace))
                    except OperationalError:
                        db.close()
                    except BaseException:
                        db.close()
                        raise

    def close(self):
        with self._lock:
            self._closed = True
            for db in self._idle:
                db.close()
            self._idle.clear()


def connect(credential, *, controller_term=None, managed=True, **options):
    import psycopg
    from .controller_lease import term_for

    dsn = Path(credential).read_text().strip()
    if not dsn:
        raise ValueError("Empty PostgreSQL connection credential")
    connection = psycopg.connect(dsn, autocommit=True, **options)
    try:
        connection.execute("SET search_path TO sim_platform")
        connection.execute("SET TIME ZONE 'UTC'")
        term = controller_term or term_for()
        if term is not None:
            term.bind(connection)
        owner = _application_connections.get()
        if managed and owner is not None:
            stack, sessions = owner
            stack.callback(connection.close)
            sessions.append(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def _versions(scope="business"):
    if scope not in SCHEMA_SCOPES:
        raise ValueError("Unknown PostgreSQL schema scope")
    pattern = "[0-9][0-9][0-9]_*.sql"
    paths = sorted(MIGRATIONS.glob(pattern))
    if scope == "identity":
        # Existing directory databases retain the shared 1–23 digests and their
        # original identity migration numbers. Later business DDL is independent.
        if len(paths) < IDENTITY_BASE_VERSION:
            raise RuntimeError("The invitation directory baseline is incomplete")
        paths = paths[:IDENTITY_BASE_VERSION] + sorted(IDENTITY_MIGRATIONS.glob(pattern))
    versions = []
    for path in paths:
        version = int(path.name.split("_", 1)[0])
        if version != len(versions) + 1:
            raise RuntimeError("PostgreSQL schema migration versions must be consecutive")
        body = path.read_bytes()
        versions.append((version, sha256(body).hexdigest(), body.decode()))
    return versions


def require_schema(connection, *, scope="business"):
    versions = _versions(scope)
    expected = [(version, digest) for version, digest, _ in versions]
    with connection.cursor() as cursor:
        from psycopg.rows import tuple_row

        cursor.row_factory = tuple_row
        cursor.execute("SELECT to_regclass('sim_platform.schema_migrations')")
        if cursor.fetchone()[0] is None:
            raise RuntimeError("PostgreSQL schema is uninitialized; run the schema migration command")
        cursor.execute("SELECT version,sha256 FROM sim_platform.schema_migrations ORDER BY version")
        if cursor.fetchall() != expected:
            raise RuntimeError("Incompatible PostgreSQL schema version or migration digest")


def migrate(credential, *, scope="business"):
    with connect(credential) as connection, connection.transaction():
        # Serialize first installation as well as concurrent version upgrades.
        connection.execute("SELECT pg_advisory_xact_lock(184923151, 1)")
        connection.execute("CREATE SCHEMA IF NOT EXISTS sim_platform")
        connection.execute("""CREATE TABLE IF NOT EXISTS sim_platform.schema_migrations (
            version integer PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        versions = _versions(scope)
        applied = connection.execute(
            "SELECT version,sha256 FROM sim_platform.schema_migrations ORDER BY version"
        ).fetchall()
        if applied != [(version, digest) for version, digest, _ in versions[: len(applied)]]:
            raise RuntimeError("Unknown or altered PostgreSQL schema migration")
        for version, digest, sql in versions[len(applied) :]:
            connection.execute(sql, prepare=False)
            connection.execute(
                "INSERT INTO sim_platform.schema_migrations(version,sha256) VALUES (%s,%s)", (version, digest)
            )
        return len(versions)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Apply versioned platform migrations to the selected PostgreSQL database"
    )
    parser.add_argument("--credential-file", type=Path, default=credential_path())
    parser.add_argument("--scope", choices=SCHEMA_SCOPES, default="business")
    args = parser.parse_args()
    if args.credential_file is None:
        parser.error("a database credential file is required")
    print(f"PostgreSQL schema version {migrate(args.credential_file, scope=args.scope)}")
