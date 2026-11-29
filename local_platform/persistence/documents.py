"""Generation metadata in the configured control database, independent of artifact bytes."""

from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import threading

from .postgres import Sessions, connect, require_schema
from .controller_lease import check_write


class PostgresDocuments:
    def __init__(self, credential):
        self.credential = credential
        self.db = connect(credential)
        self.sessions = Sessions(credential, term=getattr(self.db, "controller_term", None))
        self.lock = threading.RLock()
        try:
            require_schema(self.db)
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def transaction(self):
        with self.lock, self.db.transaction():
            check_write(self.db)
            state = self.db.execute("SELECT state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
            if not state or state[0] != "ACTIVE":
                raise RuntimeError("Domain writes are frozen")
            self.db.execute("SELECT pg_advisory_xact_lock(hashtextextended('generation-documents',943))")
            yield

    @contextmanager
    def dataset_access(self, identifier, *, exclusive):
        # Each reader owns a separate session. Closing its connection releases the
        # advisory lock even when the process exits halfway through an export.
        with closing(connect(self.credential, controller_term=getattr(self.db, "controller_term", None))) as db:
            command = ("SELECT pg_try_advisory_lock(hashtextextended(%s,7294))" if exclusive
                       else "SELECT pg_advisory_lock_shared(hashtextextended(%s,7294))")
            result = db.execute(command, (identifier,)).fetchone()[0]
            yield bool(result) if exclusive else True

    def read(self, namespace, name, limit):
        with self.lock:
            row = self.db.execute(
                """SELECT CASE WHEN octet_length(contents)<= %s THEN contents END,sha256
                FROM domain_documents WHERE namespace=%s AND name=%s""",
                (limit, namespace, name),
            ).fetchone()
        if row is None:
            raise FileNotFoundError(name)
        raw, digest = row
        if raw is None or sha256(raw).hexdigest() != digest:
            raise ValueError("Oversized or corrupt generation record")
        return raw

    def write(self, namespace, name, contents):
        digest = sha256(contents).hexdigest()
        from .business_queue import admission_errors, current_reservation, current_work, current_owner
        with admission_errors(), self.transaction():
            if current_work() is not None:
                self.db.execute("SELECT set_config('sim_platform.executing_work',%s,true),set_config('sim_platform.dispatch_owner',%s,true)",
                                (current_work(), current_owner()))
            reservation = current_reservation()
            if reservation is not None:
                self.db.execute("SELECT set_config('sim_platform.input_reservation',%s,true)", (reservation,))
            self.db.execute(
                """INSERT INTO domain_documents(namespace,name,contents,sha256) VALUES(%s,%s,%s,%s)
                ON CONFLICT(namespace,name) DO UPDATE SET contents=excluded.contents,sha256=excluded.sha256
                WHERE domain_documents.contents IS DISTINCT FROM excluded.contents""",
                (namespace, name, contents, digest),
            )

    def native_validation_for_release(self, target):
        """Find the immutable per-job receipt of a previously prepared version after a rollback."""
        with self.lock:
            row = self.db.execute(
                """SELECT j.job_id FROM generation_plan_checks c
                   JOIN generation_jobs j ON j.plan_id=c.plan_id
                   JOIN domain_documents d ON d.namespace='native-validation-records' AND d.name=j.job_id||'.json'
                   WHERE c.target_sha=%s AND c.phase='SUCCEEDED'
                   ORDER BY j.created_at DESC,j.job_id DESC LIMIT 1""", (target,),
            ).fetchone()
        return row[0] if row else None

    def jobs_for_plan(self, plan_id):
        with self.lock:
            return [
                row[0]
                for row in self.db.execute(
                    "SELECT job_id FROM generation_jobs WHERE plan_id=%s ORDER BY created_at,job_id", (plan_id,)
                )
            ]

    def names(self, namespace):
        with self.lock:
            return [
                r[0]
                for r in self.db.execute(
                    'SELECT name FROM domain_documents WHERE namespace=%s ORDER BY name COLLATE "C"', (namespace,)
                )
            ]

    def stamp(self, namespace, name):
        with self.lock:
            row = self.db.execute(
                "SELECT revision,sha256 FROM domain_documents WHERE namespace=%s AND name=%s", (namespace, name)
            ).fetchone()
        return tuple(row) if row else None

    def close(self):
        self.sessions.close()
        with self.lock:
            self.db.close()
