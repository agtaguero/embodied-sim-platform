"""Transactional, bounded comparison cache for replicas with independent disks."""
from contextlib import ExitStack, contextmanager
import json

from fastapi import HTTPException


_MEMBERS = ("index.sqlite3", "report.json")
_CHUNK = 1024 * 1024


class SharedReportUnavailable(HTTPException):
    def __init__(self):
        super().__init__(503, "报告存储暂不可用", headers={"Retry-After": "2"})


class SharedReportCache:
    def __init__(self, sessions):
        self.sessions = sessions

    @contextmanager
    def _connection(self):
        from psycopg import OperationalError
        try:
            with self.sessions.borrow() as db:
                yield db
        except OperationalError as exc:
            raise SharedReportUnavailable() from exc

    def identity(self, identifier):
        with self._connection() as db:
            row = db.execute("""SELECT metadata_sha,metadata IS NULL FROM comparison_reports
                WHERE id=%s AND expires_at>clock_timestamp()""", (identifier,)).fetchone()
        if row and row[1]:
            raise HTTPException(410, "报告已被清理，请重新生成")
        return row[0] if row else None

    def publish(self, identifier, directory, limits, *, adopt=False):
        raw = (directory / "metadata.json").read_bytes()
        record = json.loads(raw)
        with self._connection() as db, db.transaction():
            # Only publications share this lock. Readers see an entire old or new snapshot.
            db.execute("SELECT pg_advisory_xact_lock(184923151, 912)")
            db.execute("DELETE FROM comparison_reports WHERE expires_at<=clock_timestamp()")
            if adopt and db.execute("SELECT to_timestamp(%s)<=clock_timestamp()",
                                    (record["expires_timestamp"],)).fetchone()[0]:
                raise HTTPException(410, "报告已过期，请重新生成")
            existing = db.execute("SELECT metadata FROM comparison_reports WHERE id=%s", (identifier,)).fetchone()
            if existing and existing[0] is not None:
                return json.loads(existing[0])["snapshot"]
            if existing:
                if adopt:
                    raise HTTPException(410, "报告已被清理，请重新生成")
                db.execute("DELETE FROM comparison_reports WHERE id=%s", (identifier,))
            retained = db.execute("""SELECT id,storage_bytes FROM comparison_reports
                WHERE metadata IS NOT NULL ORDER BY created_at DESC,id DESC""").fetchall()
            total = record["storage_bytes"] + sum(size for _, size in retained)
            while retained and (len(retained) >= limits.max_reports or total > limits.max_cache_bytes):
                oldest, size = retained.pop()
                # Remember eviction through the original TTL. A pre-upgrade
                # replica must not re-import a cold historical copy on a GET.
                db.execute("DELETE FROM comparison_report_chunks WHERE report_id=%s", (oldest,))
                db.execute("UPDATE comparison_reports SET metadata=NULL,storage_bytes=0 WHERE id=%s", (oldest,))
                total -= size
            db.execute("""INSERT INTO comparison_reports VALUES(%s,%s,%s,to_timestamp(%s),to_timestamp(%s),%s)""",
                       (identifier, record["sha256"], raw, record["created_timestamp"],
                        record["expires_timestamp"], record["storage_bytes"]))
            for member in _MEMBERS:
                with (directory / member).open("rb") as stream:
                    for index, chunk in enumerate(iter(lambda: stream.read(_CHUNK), b"")):
                        db.execute("INSERT INTO comparison_report_chunks VALUES (%s,%s,%s,%s)",
                                   (identifier, member, index, chunk))
        return record["snapshot"]

    def restore(self, identifier, directory, limit):
        with self._connection() as db, db.transaction(), ExitStack() as stack:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            row = db.execute("""SELECT metadata,storage_bytes,metadata_sha FROM comparison_reports
                WHERE id=%s AND metadata IS NOT NULL AND expires_at>clock_timestamp()""", (identifier,)).fetchone()
            if row is None:
                raise HTTPException(410, "报告不存在或已被清理，请重新生成")
            metadata, size, checksum = row
            if size > limit:
                raise HTTPException(413, "报告超过缓存容量上限")
            (directory / "metadata.json").write_bytes(metadata)
            streams = {name: stack.enter_context((directory / name).open("xb")) for name in _MEMBERS}
            remaining = size - len(metadata)
            with db.cursor(name="report_chunks") as cursor:
                cursor.itersize = 1
                cursor.execute("""SELECT member,contents FROM comparison_report_chunks
                    WHERE report_id=%s ORDER BY member,ordinal""", (identifier,))
                for name, chunk in cursor:
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise HTTPException(409, "报告文件超过登记大小")
                    streams[name].write(chunk)
            if remaining:
                raise HTTPException(409, "报告文件大小与登记信息不一致")
        return size, checksum
