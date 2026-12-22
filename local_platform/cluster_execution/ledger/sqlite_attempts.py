"""Local attempt ledger, including upgrades for existing single-owner databases."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import secrets
import sqlite3
import threading

from local_platform.cluster_execution.models import AttemptConflict


class SQLiteAttemptDatabase:
    input_subdirectory = "json_extract(envelope,'$.payload.input_subdirectory')"

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._owner_fd = os.open(
            self.directory / "cluster-attempts.owner.lock",
            os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(self._owner_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self._owner_fd)
            self._owner_fd = None
            raise AttemptConflict("Another controller owns this remote attempt ledger") from exc
        self.path = self.directory / "cluster-attempts.sqlite3"
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        os.chmod(self.path, 0o600)
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS remote_attempts(
                fencing_token INTEGER PRIMARY KEY AUTOINCREMENT,
                attempt_id TEXT NOT NULL UNIQUE,
                scope TEXT NOT NULL, run_id TEXT NOT NULL,
                request_sha256 TEXT NOT NULL, envelope TEXT NOT NULL,
                namespace TEXT NOT NULL, job_name TEXT NOT NULL UNIQUE,
                job_uid TEXT, pod_uid TEXT, state TEXT NOT NULL,
                worker_token TEXT NOT NULL, worker_token_sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL, submitted_at TEXT, started_at TEXT,
                heartbeat_at TEXT, finished_at TEXT, cancelled_at TEXT,
                result TEXT, result_sha256 TEXT, bootstrap TEXT, progress TEXT,
                job_manifest TEXT, job_manifest_sha256 TEXT, pending_input TEXT, input_audit_sha256 TEXT,
                cleanup_complete INTEGER NOT NULL DEFAULT 0, objects_cleaned INTEGER NOT NULL DEFAULT 0,
                cleanup_at TEXT, pending_reason TEXT, last_error TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_unreclaimed_remote_attempt
                ON remote_attempts(scope,run_id) WHERE cleanup_complete=0;
            CREATE INDEX IF NOT EXISTS remote_attempt_by_run
                ON remote_attempts(scope,run_id,fencing_token DESC);
            CREATE INDEX IF NOT EXISTS remote_attempt_by_input
                ON remote_attempts(json_extract(envelope,'$.payload.input_subdirectory'),cleanup_complete);
            CREATE TABLE IF NOT EXISTS remote_pods(
                attempt_id TEXT NOT NULL REFERENCES remote_attempts(attempt_id),
                uid TEXT NOT NULL, name TEXT NOT NULL, node TEXT,
                phase TEXT NOT NULL, terminal INTEGER NOT NULL DEFAULT 0,
                requires_exit INTEGER CHECK(requires_exit IN (0,1)),
                last_seen TEXT NOT NULL, PRIMARY KEY(attempt_id,uid));
            CREATE TABLE IF NOT EXISTS remote_model_qualifications(
                model_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES remote_attempts(attempt_id),
                qualification_sha256 TEXT NOT NULL, profile_sha256 TEXT NOT NULL, image_digest TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS remote_external_validations(
                model_id TEXT NOT NULL, deployment_id TEXT NOT NULL,
                proof_sha256 TEXT NOT NULL, attempt_id TEXT NOT NULL REFERENCES remote_attempts(attempt_id),
                profile_sha256 TEXT NOT NULL, image_digest TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(model_id,deployment_id));
        """)
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(remote_attempts)")}
        if "requires_exit" not in {row[1] for row in self.connection.execute("PRAGMA table_info(remote_pods)")}:
            self.connection.execute(
                "ALTER TABLE remote_pods ADD COLUMN requires_exit INTEGER CHECK(requires_exit IN (0,1))"
            )
        if "progress" not in columns:
            self.connection.execute("ALTER TABLE remote_attempts ADD COLUMN progress TEXT")
        for column in ("job_manifest", "job_manifest_sha256", "pending_input", "input_audit_sha256"):
            if column not in columns:
                self.connection.execute("ALTER TABLE remote_attempts ADD COLUMN " + column + " TEXT")
        if "objects_cleaned" not in columns:
            self.connection.execute(
                "ALTER TABLE remote_attempts ADD COLUMN objects_cleaned INTEGER NOT NULL DEFAULT 0"
            )

    @contextmanager
    def transaction(self, *, run=None, attempt_id=None, proof=None):
        with self.lock:
            if self.connection.in_transaction:
                self.connection.execute("SAVEPOINT attempt_operation")
                try:
                    yield
                except BaseException:
                    self.connection.execute("ROLLBACK TO attempt_operation")
                    raise
                finally:
                    self.connection.execute("RELEASE attempt_operation")
                return
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.connection.execute("COMMIT")
            except BaseException:
                self.connection.execute("ROLLBACK")
                raise

    def lock_gpu_grants(self, devices):
        # BEGIN IMMEDIATE already excludes a second writer across all devices.
        if not self.connection.in_transaction:
            raise RuntimeError("GPU grants require a write transaction")

    def execute(self, statement, parameters=()):
        return self.connection.execute(statement, parameters)

    def cache_version(self):
        return None if self.connection.in_transaction else self.connection.total_changes

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def issue_token(attempt_id):
        token = secrets.token_urlsafe(32)
        return token, token

    @staticmethod
    def recover_token(row):
        return row["worker_token"]

    def close(self):
        with self.lock:
            self.connection.close()
            if self._owner_fd is not None:
                os.close(self._owner_fd)
                self._owner_fd = None
