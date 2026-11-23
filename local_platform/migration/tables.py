"""Stream domain rows between a drained SQLite source and its reviewed PostgreSQL schema."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json

from psycopg import sql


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


def source_tables(source, target, schema):
    errors = source.execute("PRAGMA foreign_key_check").fetchone()
    if errors:
        raise ValueError(f"Legacy foreign-key error in {schema}.{errors[0]}")
    for (name,) in source.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ):
        definition = table_definition(target, schema, name)
        actual = [r[1] for r in source.execute("PRAGMA table_info(" + quote(name) + ")")]
        if set(actual) != {n for n, _ in definition.columns}:
            raise ValueError(f"Domain columns do not match the migrated contract for {definition.identity}")
        yield definition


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
