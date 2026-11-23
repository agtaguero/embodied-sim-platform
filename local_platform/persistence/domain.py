"""Database sessions for domain repositories shared by historical and new records."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import os
import sqlite3

from .postgres import credential_path


DOMAIN_FILES = {
    "runs": "platform.sqlite3",
    "protocols": "protocol-plans/plans.sqlite3",
    "compositions": "composed-evaluations/compositions.sqlite3",
    "models": "models.sqlite3",
    "model_registry": "model-registry.sqlite3",
    "external_validations": "external-model-validations/jobs.sqlite3",
    "assets": "data-assets.sqlite3",
    "resources": "resources/resources.sqlite3",
    "batches": "generation-batches/batches.sqlite3",
}


def selected_backend():
    backend = os.environ.get("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    if backend not in {"sqlite", "postgresql"}:
        raise ValueError("Unknown control-plane domain database backend")
    if backend == "postgresql" and credential_path() is None:
        raise ValueError("The PostgreSQL domain backend requires a database credential file")
    return backend


def connect_domain(path, domain, *, rows=True, timeout=10, readonly=False):
    if domain not in DOMAIN_FILES:
        raise ValueError("Unregistered database domain")
    if selected_backend() == "postgresql":
        from .domain_postgres import DomainConnection
        from .controller_lease import term_for

        return DomainConnection(credential_path(), domain, readonly=readonly, controller_term=term_for(path))
    path = Path(path)
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout)
    else:
        db = sqlite3.connect(path, check_same_thread=False, timeout=timeout)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
    if rows:
        db.row_factory = sqlite3.Row
    return db


def local_schema(db, statement):
    """The local adapter initializes on open. PostgreSQL installs reviewed, versioned DDL offline."""
    if isinstance(db, sqlite3.Connection):
        db.executescript(statement)


def local_statement(db, statement):
    if isinstance(db, sqlite3.Connection):
        return db.execute(statement)


def has_table(db, table):
    if isinstance(db, sqlite3.Connection):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
    return db.execute(
        "SELECT to_regclass(format('%I.%I', current_schema(), ?::text)) IS NOT NULL", (table,)
    ).fetchone()[0]


def table_names(db):
    query = (
        "SELECT name FROM sqlite_master WHERE type='table'"
        if isinstance(db, sqlite3.Connection)
        else "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=current_schema()"
    )
    return {row[0] for row in db.execute(query)}


@contextmanager
def read_snapshot(path, domain):
    db = connect_domain(path, domain, readonly=True)
    try:
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


def integrity_errors():
    if selected_backend() == "postgresql":
        from psycopg import IntegrityError

        return (sqlite3.IntegrityError, IntegrityError)
    return (sqlite3.IntegrityError,)
