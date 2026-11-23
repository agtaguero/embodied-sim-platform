"""Continue the original generation log cursor across processes and migrated archives."""

from __future__ import annotations

import json
from psycopg.types.json import Jsonb

from local_platform.native.content import canonical

LIMIT = 32 * 1024**2


class GenerationJournal:
    def __init__(self, documents, files):
        self.documents = documents
        self.files = files

    def _head(self, directory, db):
        job = directory.name
        row = db.execute("SELECT last_cursor,bytes FROM generation_log_heads WHERE job_id=%s FOR UPDATE", (job,)).fetchone()
        if row is not None:
            return row
        paths = self.files.hydrate(directory / "logs.jsonl")
        db.execute("INSERT INTO generation_log_heads VALUES(%s,0,0)", (job,))
        cursor = size = 0
        if paths:
            with paths[0].open("rb") as old:
                for raw in old:
                    record = json.loads(raw)
                    if record["cursor"] != cursor + 1 or size > LIMIT:
                        raise ValueError("Invalid migrated generation log cursor or size")
                    cursor += 1
                    size += len(raw)
                    db.execute("INSERT INTO generation_log_lines VALUES(%s,%s,%s)", (job, cursor, Jsonb(record)))
            db.execute("UPDATE generation_log_heads SET last_cursor=%s,bytes=%s WHERE job_id=%s", (cursor, size, job))
        return cursor, size

    def append(self, directory, timestamp, level, message):
        db = self.documents.db
        with self.documents.transaction():
            cursor, size = self._head(directory, db)
            if size > LIMIT:
                return
            record = {"cursor": cursor + 1, "time": timestamp, "level": level, "message": str(message)[:16000]}
            db.execute("INSERT INTO generation_log_lines VALUES(%s,%s,%s)", (directory.name, cursor + 1, Jsonb(record)))
            db.execute("UPDATE generation_log_heads SET last_cursor=%s,bytes=%s WHERE job_id=%s",
                       (cursor + 1, size + len(canonical(record)) + 1, directory.name))

    def read(self, directory, cursor):
        db = self.documents.db
        with self.documents.lock:
            # Initialize once on cold read, then other replicas can serve concurrent cursor queries.
            if db.execute("SELECT 1 FROM generation_log_heads WHERE job_id=%s", (directory.name,)).fetchone() is None:
                with self.documents.transaction():
                    self._head(directory, db)
            rows = db.execute("SELECT record FROM generation_log_lines WHERE job_id=%s AND cursor>%s "
                              "ORDER BY cursor LIMIT 2000", (directory.name, cursor)).fetchall()
        values = [r[0] for r in rows]
        return {"lines": values, "cursor": values[-1]["cursor"] if values else cursor}
