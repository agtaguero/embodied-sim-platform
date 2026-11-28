"""Short PostgreSQL transactions for the versioned control-plane domain schemas."""

from __future__ import annotations

import re

from psycopg import sql
from psycopg.pq import TransactionStatus

from .domain import DOMAIN_FILES
from .controller_lease import check_write
from .postgres import Sessions, connect, require_schema


class DomainRow:
    """Domain callers use names, ordinals, dict(row), and sequence unpacking."""

    def __init__(self, names, values):
        self._names = names
        self._values = tuple(values)

    def keys(self):
        return self._names

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __getitem__(self, key):
        return self._values[self._names.index(key) if isinstance(key, str) else key]


def domain_rows(cursor):
    columns = tuple(c.name for c in cursor.description or ())
    keep = tuple(i for i, name in enumerate(columns) if name != "_ordinal")
    names = tuple(columns[i] for i in keep)
    return lambda values: DomainRow(names, (values[i] for i in keep))


class DomainConnection:
    dialect = "postgresql"

    def __init__(self, credential, domain, *, readonly=False, controller_term=None):
        if domain not in DOMAIN_FILES:
            raise ValueError("Unregistered PostgreSQL domain")
        self.domain = domain
        self.credential = credential
        self.readonly = readonly
        self.connection = connect(credential, row_factory=domain_rows, controller_term=controller_term)
        self.sessions = Sessions(credential, term=controller_term)
        self._contexts = []
        try:
            require_schema(self.connection)
            self.connection.execute(
                sql.SQL("SET search_path TO {},sim_platform").format(sql.Identifier("sim_" + domain))
            )
            if readonly:
                self.connection.execute("SET default_transaction_read_only=on")
            row = self.connection.execute("SELECT state FROM sim_platform.domain_authority WHERE singleton").fetchone()
            if row is None or row[0] not in ({"ACTIVE", "FROZEN", "VERIFIED"} if readonly else {"ACTIVE"}):
                raise RuntimeError("The selected PostgreSQL domain database has no active verified authority")
        except BaseException:
            self.connection.close()
            raise

    @property
    def in_transaction(self):
        return self.connection.info.transaction_status != TransactionStatus.IDLE

    def _begin_write(self):
        if self.readonly:
            raise RuntimeError("A read snapshot cannot acquire database write ownership")
        self.connection.execute("BEGIN")
        try:
            check_write(self.connection)
            state = self.connection.execute(
                "SELECT state FROM sim_platform.domain_authority WHERE singleton FOR SHARE"
            ).fetchone()
            if not state or state[0] != "ACTIVE":
                raise RuntimeError("Domain writes are frozen")
            from .business_queue import current_work, current_owner
            if current_work() is not None:
                self.connection.execute("SELECT set_config('sim_platform.executing_work',%s,true),set_config('sim_platform.dispatch_owner',%s,true)",
                                (current_work(), current_owner()))
            # Legacy BEGIN IMMEDIATE serialized a domain's writers even when
            # the business or idempotency row did not exist yet.
            self.connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,943))", (self.domain,))
        except BaseException:
            self.rollback()
            raise

    def _statement(self, statement, parameters):
        statement = re.sub(r"\browid\b", "_ordinal", statement, flags=re.I)
        if parameters:
            statement = statement.replace("%", "%%").replace("?", "%s")
        return statement

    @staticmethod
    def _parameters(parameters):
        return tuple(int(value) if type(value) is bool else value for value in parameters)

    def execute(self, statement, parameters=()):
        command = statement.lstrip().split(None, 1)[0].upper()
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            self._begin_write()
            return self.connection.cursor()
        if command == "BEGIN":
            return self.connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        if (
            command in {"INSERT", "UPDATE", "DELETE"}
            and self.connection.info.transaction_status == TransactionStatus.IDLE
        ):
            self._begin_write()
        from .business_queue import admission_errors
        with admission_errors():
            return self.connection.execute(
                self._statement(statement, parameters), self._parameters(parameters) if parameters else None
            )

    def executemany(self, statement, rows):
        if self.connection.info.transaction_status == TransactionStatus.IDLE:
            self._begin_write()
        cursor = self.connection.cursor()
        from .business_queue import admission_errors
        with admission_errors():
            cursor.executemany(self._statement(statement, True), (self._parameters(row) for row in rows))
        return cursor

    def __enter__(self):
        if self.connection.info.transaction_status == TransactionStatus.IDLE:
            self._begin_write()
            nested = None
        elif not self._contexts:
            # As with sqlite3.Connection, an outer context may adopt a transaction
            # begun by a preceding explicit BEGIN or a DML statement.
            nested = None
        else:
            nested = self.connection.transaction()
            nested.__enter__()
        self._contexts.append(nested)
        return self

    def __exit__(self, kind, value, traceback):
        nested = self._contexts.pop()
        if nested is not None:
            return nested.__exit__(kind, value, traceback)
        if kind is None:
            self.commit()
        else:
            self.rollback()

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.sessions.close()
        self.connection.close()
