"""PostgreSQL transactions for the fenced cluster attempt repository."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import hmac
import json
from pathlib import Path
import threading
from uuid import UUID

from local_platform.cluster_execution.models import AttemptFenced
from local_platform.persistence.postgres import connect, require_schema
from local_platform.persistence.controller_lease import check_write


class LedgerRow(dict):
    """SQL result accessible by column name or ordinal, as in the local ledger."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def ledger_rows(cursor):
    names = [column.name for column in cursor.description or ()]

    def make_row(values):
        return LedgerRow(
            zip(
                names,
                (
                    v.isoformat() if isinstance(v, datetime) else str(v) if isinstance(v, UUID) else v
                    for v in values
                ),
            )
        )

    return make_row


class PostgresAttemptDatabase:
    path = None
    input_subdirectory = "(envelope::jsonb #>> '{payload,input_subdirectory}')"

    def __init__(self, credential, worker_credential):
        self.lock = threading.RLock()
        self.credential = credential
        self._signing_key = Path(worker_credential).read_bytes() if worker_credential is not None else None
        if self._signing_key is not None and len(self._signing_key) < 32:
            raise ValueError("Attempt credential key requires at least 32 bytes")
        self.connection = connect(credential, row_factory=ledger_rows)
        try:
            require_schema(self.connection)
        except BaseException:
            self.connection.close()
            raise

    @contextmanager
    def transaction(self, *, run=None, attempt_id=None, proof=None, read_only=False):
        with self.lock, self.connection.transaction():
            if not read_only:
                from .errors import AdmissionPaused
                check_write(self.connection)
                state = self.connection.execute("SELECT state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
                if state["state"] not in {"EMPTY","ACTIVE"}:
                    raise AdmissionPaused("DOMAIN_AUTHORITY_FROZEN")
            if proof is not None:
                # An unregistered model has no row yet. Creation and revocation
                # for the same qualification must contend on the same lock.
                key = json.dumps(proof, separators=(",", ":"))
                self.connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 2841))", (key,))
            if run is not None:
                self.connection.execute(
                    """INSERT INTO remote_runs(scope,run_id) VALUES(%s,%s)
                    ON CONFLICT(scope,run_id) DO NOTHING""",
                    run,
                )
                self.connection.execute(
                    "SELECT 1 FROM remote_runs WHERE scope=%s AND run_id=%s FOR UPDATE", run
                )
            elif attempt_id is not None:
                self.connection.execute(
                    """SELECT 1 FROM remote_runs r JOIN remote_attempts a
                    ON (r.scope,r.run_id)=(a.scope,a.run_id) WHERE a.attempt_id=%s FOR UPDATE OF r""",
                    (attempt_id,),
                )
                self.connection.execute(
                    """SELECT 1 FROM tasks t JOIN task_attempts a ON t.id=a.task_id
                    WHERE a.attempt_id=%s FOR UPDATE OF t""",
                    (attempt_id,),
                )
                self.connection.execute(
                    "SELECT 1 FROM remote_attempts WHERE attempt_id=%s FOR UPDATE", (attempt_id,)
                )
            from psycopg import Error
            try:
                yield
            except Error as exc:
                if exc.sqlstate == "P0503" and exc.diag.message_primary == "STORAGE_ADMISSION_PAUSED":
                    from .errors import AdmissionPaused
                    raise AdmissionPaused("STORAGE_ADMISSION_PAUSED") from exc
                if exc.sqlstate == "P0413" and exc.diag.message_primary == "PROJECT_UPLOAD_LIMIT":
                    from .errors import UploadTooLarge
                    raise UploadTooLarge("PROJECT_UPLOAD_LIMIT") from exc
                if exc.sqlstate == "P0429" and exc.diag.message_primary == "PROJECT_STORAGE_LIMIT":
                    from .errors import QueueFull
                    raise QueueFull("PROJECT_STORAGE_LIMIT") from exc
                raise

    def lock_gpu_grants(self, devices):
        # The next SELECT must see commits made while waiting for a device.
        # Savepoint locks are held until the enclosing grant transaction ends.
        if self.connection.execute("SHOW transaction_isolation").fetchone()[0] != "read committed":
            raise AttemptFenced("GPU grants require READ COMMITTED isolation")
        for device in sorted(devices):
            self.connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 7825))", (device,)
            )

    def execute(self, statement, parameters=()):
        # Only static ledger SQL uses these positional placeholders. Parameter
        # values remain bound by the PostgreSQL driver.
        return self.connection.execute(statement.replace("?", "%s"), parameters)

    def now(self):
        return self.connection.execute("SELECT clock_timestamp()").fetchone()[0]

    @staticmethod
    def cache_version():
        return None  # Other database sessions may have committed since the last read.

    def issue_token(self, attempt_id):
        if self._signing_key is None:
            raise AttemptFenced("Only the orchestrator can issue an attempt credential")
        token = hmac.new(
            self._signing_key, b"sim-platform-worker-v1\0" + attempt_id.encode(), hashlib.sha256
        ).hexdigest()
        return token, None

    def recover_token(self, row):
        token, _ = self.issue_token(row["attempt_id"])
        if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), row["worker_token_sha256"]):
            raise AttemptFenced("The mounted credential cannot recover the original attempt token")
        return token

    def close(self):
        with self.lock:
            self.connection.close()
