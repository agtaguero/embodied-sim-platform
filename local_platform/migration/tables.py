"""Stream domain rows between a drained SQLite source and its reviewed PostgreSQL schema."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json


# GLOB treats the underscore in SQLite's reserved prefix literally.
SQLITE_TABLES = "SELECT name,sql FROM sqlite_master WHERE type='table' AND lower(name) NOT GLOB 'sqlite_*'"


def quote(name):
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class DomainTable:
    schema: str
    name: str
    columns: tuple
    primary_key: tuple
    ordinal: bool

    @property
    def identity(self):
        return self.schema + "." + self.name

    @property
    def target(self):
        # SQLite snapshots and offline workstation plans use this module without a PostgreSQL driver.
        from psycopg import sql

        return sql.Identifier(self.schema, self.name)

    @property
    def stored_columns(self):
        return tuple(name for name, _ in self.columns) + (("_ordinal",) if self.ordinal else ())

    def source_query(self):
        fields = [quote(name) for name, _ in self.columns]
        if self.ordinal:
            fields.append("rowid")
        order = [quote(name) + " COLLATE BINARY" for name in self.primary_key]
        return "SELECT " + ",".join(fields) + " FROM " + quote(self.name) + " ORDER BY " + ",".join(order)

    def target_query(self):
        from psycopg import sql

        types = dict(self.columns)
        order = [
            sql.Identifier(k) + (sql.SQL(' COLLATE "C"') if types[k] == "text" else sql.SQL(""))
            for k in self.primary_key
        ]
        return sql.SQL("SELECT {} FROM {} ORDER BY {}").format(
            sql.SQL(",").join(map(sql.Identifier, self.stored_columns)), self.target, sql.SQL(",").join(order)
        )


def table_definition(db, schema, name):
    columns = db.execute(
        """SELECT column_name,data_type FROM information_schema.columns
        WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""",
        (schema, name),
    ).fetchall()
    keys = db.execute(
        """SELECT a.attname FROM pg_constraint c
        CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(num,ordinal)
        JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num
        WHERE c.conrelid=to_regclass(format('%%I.%%I',%s::text,%s::text)) AND c.contype='p' ORDER BY k.ordinal""",
        (schema, name),
    ).fetchall()
    if not columns or not keys:
        raise ValueError(f"No versioned domain table with stable keys for {schema}.{name}")
    return DomainTable(
        schema,
        name,
        tuple(row for row in columns if row[0] != "_ordinal"),
        tuple(row[0] for row in keys),
        any(row[0] == "_ordinal" for row in columns),
    )


# The removed RoboCasa/RoboTwin v2 services (c9a5a02c^) left these tables
# in platform.sqlite3. Bind the whitespace-normalized sqlite_master.sql
# from their ledger.py and service.py to each exact table name.
_RETIRED_RUN_DDL = {
    "robocasa_attempts": "e3331acf0fb7f2802b7f864431f3d344887f3a26bde51c94fc89ccc8985d142e",
    "robocasa_execution_keys": "db77f7baa861cc28ed8a32b0173117d682ddb005fb2bf389a24004048d90d655",
    "robocasa_executions": "db453df6d4310e101d557b3ed63ba32c08a9444a90ab29b30a65b35bd3df0c94",
    "robocasa_keys": "a349a94045148904474bccb73dbc51bae7d096acd574b3a37edaf3cdf9080d89",
    "robocasa_stream_runs": "709b1dc0df32b7e261d897b855b92a4ae19693f030d8f324d2972900c8e28828",
    "robocasa_streams": "a315af8bab37d54053c068215b86221ab5d17f52cdd761e94c6da66d631af08b",
    "robotwin_admission_attempts": "bae777e7a22f928377004d69f7c5447fab9ea4415143ea8d8bab6481051203d9",
    "robotwin_admission_events": "047029a905449054fa92ec2f3904f50094eb9d5809b95d65dcdb6aa0e4abdd00",
    "robotwin_admission_keys": "0088066b5363248f7a994b5678e8ac7698d7c37e1f563fde702bf70370e0b4de",
    "robotwin_admission_slots": "7af914cdb7f2876432b47d7e9122f2be4908c6fe54c9813837b1907492ea15ce",
    "robotwin_admission_streams": "68ef7e848138731c6e02a9a8e035c7b2933a7f2d2731f0dde559f9aab250fa54",
    "robotwin_execution_keys": "f76e14a0cfbaa8f5b35e3c4d4785a5a40c6cf07d68946bc3d2add52f31bc5e8d",
    "robotwin_executions": "ef72f8b359d8ff69eaa1d6b3c5cd7b7d373fbee516534dd9efc5826a73bf88f0",
    "robotwin_stream_runs": "0b3afa63f0a824111778f0fa31478bb9987158867b2c811e2d16aba9069e2a2e",
}


def verify_retained_tables(source, names):
    # Also run after reverse writes, since SQLite triggers may modify other tables.
    for name in names:
        if source.execute("SELECT 1 FROM " + quote(name) + " LIMIT 1").fetchone():
            raise ValueError(f"Retired table sim_runs.{name} contains data requiring a separate migration")


def source_tables(source, target, schema):
    """Strict mapping for unsealed standalone resource catalogs."""
    return domain_tables(source, target, schema)[0]


def domain_tables(source, target, schema, *, snapshot=None):
    """Separate mapped tables from verified empty tables kept only in the SQLite template."""
    errors = source.execute("PRAGMA foreign_key_check").fetchone()
    if errors:
        raise ValueError(f"Legacy foreign-key error in {schema}.{errors[0]}")
    definitions, retained = [], []
    entries = source.execute(SQLITE_TABLES + " ORDER BY rowid").fetchall()
    if snapshot is not None and {name for name, _ in entries} != set(snapshot["tables"]):
        raise ValueError("The domain inventory differs from the sealed source")
    for name, ddl in entries:
        if snapshot is not None and schema == "sim_runs" and name in _RETIRED_RUN_DDL:
            (absent,) = target.execute(
                "SELECT to_regclass(format('%%I.%%I',%s::text,%s::text)) IS NULL", (schema, name)
            ).fetchone()
            if absent is True:
                if (sha256(" ".join(ddl.split()).encode()).hexdigest() != _RETIRED_RUN_DDL[name]
                        or snapshot["tables"][name] != measure(())
                        or type(snapshot["tables"][name]["count"]) is not int):
                    raise ValueError(f"Unrecognized or nonempty retired table {schema}.{name}")
                retained.append(name)
                continue
        definition = table_definition(target, schema, name)
        actual = [r[1] for r in source.execute("PRAGMA table_info(" + quote(name) + ")")]
        if set(actual) != {n for n, _ in definition.columns}:
            raise ValueError(f"Domain columns do not match the migrated contract for {definition.identity}")
        definitions.append(definition)
    verify_retained_tables(source, retained)
    return definitions, retained


def measure(rows, *, copy=None):
    """Hash a length-framed stream in primary-key order, preserving binary and scalar types."""
    digest = sha256()
    count = 0
    for row in rows:
        row = tuple(row)
        encoded = json.dumps(
            [
                {"binary_sha256": sha256(value).hexdigest(), "bytes": len(value)}
                if isinstance(value, (bytes, memoryview))
                else value
                for value in row
            ],
            ensure_ascii=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        count += 1
        if copy is not None:
            copy.write_row(row)
    return {"count": count, "sha256": digest.hexdigest()}


def measure_target(db, table):
    with db.cursor(name="verify_domain_rows") as cursor:
        cursor.execute(table.target_query())
        return measure(cursor)


def import_table(db, source, table, source_id, expected):
    from psycopg import sql

    with db.transaction():
        previous = db.execute(
            """SELECT row_count,sha256 FROM sim_platform.migration_progress
            WHERE source_id=%s AND part=%s""",
            (source_id, table.identity),
        ).fetchone()
        if previous is not None:
            if previous != (expected["count"], expected["sha256"]) or measure_target(db, table) != expected:
                raise ValueError(f"Prior migration checkpoint is inconsistent for {table.identity}")
            return
        if db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(table.target)).fetchone():
            raise ValueError(f"Refusing to merge a migration into a populated table: {table.identity}")
        fields = sql.SQL(",").join(map(sql.Identifier, table.stored_columns))
        with (
            db.cursor() as cursor,
            cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(table.target, fields)) as copier,
        ):
            observed = measure(source.execute(table.source_query()), copy=copier)
        if observed != expected or measure_target(db, table) != expected:
            raise ValueError(f"Domain readback differs from the frozen source: {table.identity}")
        for (field,) in db.execute(
            """SELECT column_name FROM information_schema.columns
                WHERE table_schema=%s AND table_name=%s AND is_identity='YES'""",
            (table.schema, table.name),
        ).fetchall():
            db.execute(
                sql.SQL("""SELECT setval(pg_get_serial_sequence(%s,%s),
                coalesce(max({col}),1),max({col}) IS NOT NULL) FROM {rel}""").format(
                    col=sql.Identifier(field), rel=table.target
                ),
                (table.identity, field),
            )
        db.execute(
            "INSERT INTO sim_platform.migration_progress(source_id,part,row_count,sha256) VALUES(%s,%s,%s,%s)",
            (source_id, table.identity, expected["count"], expected["sha256"]),
        )
