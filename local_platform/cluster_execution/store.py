"""Single-controller durable attempts; workers never open this SQLite database.

Completion of application work and proof of remote process reclamation are
separate facts. A missing Pod, lost heartbeat or successful DELETE proves none
of the latter. Old attempts remain fenced even after a controller restart.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import uuid

from .models import (SCHEMA, AttemptConflict, AttemptFenced, canonical_json,
                     document_digest, identifier, validate_envelope)


def _now():
    return datetime.now(timezone.utc).isoformat()


class AttemptStore:
    """The controller owns the surrounding application/data-root singleton lock."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._owner_fd = os.open(self.directory / "cluster-attempts.owner.lock",
                                 os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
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
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self._active_runs_key, self._active_runs = None, frozenset()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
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
                job_manifest TEXT, job_manifest_sha256 TEXT,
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
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(remote_attempts)")}
        if "progress" not in columns:
            self.db.execute("ALTER TABLE remote_attempts ADD COLUMN progress TEXT")
        for column in ("job_manifest", "job_manifest_sha256"):
            if column not in columns:
                self.db.execute("ALTER TABLE remote_attempts ADD COLUMN " + column + " TEXT")
        if "objects_cleaned" not in columns:
            self.db.execute("ALTER TABLE remote_attempts ADD COLUMN objects_cleaned INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def close(self):
        with self.lock:
            self.db.close()
            if self._owner_fd is not None:
                os.close(self._owner_fd)
                self._owner_fd = None

    def _row(self, attempt_id):
        row = self.db.execute("SELECT * FROM remote_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise KeyError("Remote execution attempt does not exist")
        return row

    @staticmethod
    def _public(row):
        result = {key: row[key] for key in row.keys()
                  if key not in {"worker_token", "worker_token_sha256", "job_manifest"}}
        for key in ("envelope", "result", "bootstrap", "progress"):
            result[key] = json.loads(result[key]) if result[key] is not None else None
        result["cleanup_complete"] = bool(result["cleanup_complete"])
        result["objects_cleaned"] = bool(result["objects_cleaned"])
        return result

    def get(self, attempt_id):
        with self.lock:
            return self._public(self._row(attempt_id))

    def list(self, *, unreclaimed_only=False):
        with self.lock:
            query = "SELECT * FROM remote_attempts"
            if unreclaimed_only:
                query += " WHERE cleanup_complete=0 OR objects_cleaned=0"
            return [self._public(row) for row in self.db.execute(query + " ORDER BY fencing_token")]

    def latest_for_run(self, scope, run_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM remote_attempts WHERE scope=? AND run_id=? ORDER BY fencing_token DESC LIMIT 1",
                (scope, run_id)).fetchone()
            return self._public(row) if row is not None else None

    def references_input_bundle(self, subdirectory, *, unreclaimed_only=False):
        query = "SELECT 1 FROM remote_attempts WHERE json_extract(envelope,'$.payload.input_subdirectory')=?"
        if unreclaimed_only:
            query += " AND cleanup_complete=0"
        with self.lock:
            return self.db.execute(query + " LIMIT 1", (subdirectory,)).fetchone() is not None

    def unreclaimed_run_ids(self, scope):
        with self.lock:
            # This connection is the sole ledger writer. Admission must see committed
            # changes immediately, including when an earlier transaction rolled back.
            key = (scope, self.db.total_changes)
            if not self.db.in_transaction and key == self._active_runs_key:
                return self._active_runs
            runs = frozenset(row[0] for row in self.db.execute(
                "SELECT run_id FROM remote_attempts WHERE scope=? AND cleanup_complete=0", (scope,)))
            if not self.db.in_transaction:
                self._active_runs_key, self._active_runs = key, runs
            return runs

    def create(self, *, scope, run_id, namespace, request, retry=False):
        """Idempotent submission; a retry needs explicit intent and proved cleanup."""
        identifier(scope, "scope")
        identifier(run_id, "run")
        digest = document_digest({"scope": scope, "run_id": run_id, **request})
        with self.transaction():
            previous = self.db.execute(
                "SELECT * FROM remote_attempts WHERE scope=? AND run_id=? ORDER BY fencing_token DESC LIMIT 1",
                (scope, run_id)).fetchone()
            if previous is not None:
                if not retry:
                    if previous["request_sha256"] != digest:
                        raise AttemptConflict("Task already has a different frozen execution request")
                    return self._public(previous)
                if not previous["cleanup_complete"]:
                    raise AttemptConflict("Previous attempt has no confirmed remote cleanup")
            attempt_id = "attempt-" + uuid.uuid4().hex
            job_name = "sim-" + attempt_id.removeprefix("attempt-")
            token = secrets.token_urlsafe(32)
            cursor = self.db.execute("""INSERT INTO remote_attempts
                (attempt_id,scope,run_id,request_sha256,envelope,namespace,job_name,state,
                 worker_token,worker_token_sha256,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (attempt_id, scope, run_id, digest, "{}", namespace,
                    job_name, "prepared", token, hashlib.sha256(token.encode()).hexdigest(), _now()))
            envelope = {"schema": SCHEMA, "scope": scope, "run_id": run_id, "attempt_id": attempt_id,
                        "fencing_token": cursor.lastrowid, "request_sha256": digest, **request}
            validate_envelope(envelope)
            self.db.execute("UPDATE remote_attempts SET envelope=? WHERE attempt_id=?",
                            (canonical_json(envelope).decode(), attempt_id))
            return self._public(self._row(attempt_id))

    def submission_started(self, attempt_id):
        with self.transaction():
            row = self._row(attempt_id)
            if row["state"] == "prepared":
                self.db.execute("UPDATE remote_attempts SET state='submitting',submitted_at=? WHERE attempt_id=?",
                                (_now(), attempt_id))
            elif row["state"] not in {"submitting", "submitted", "running"}:
                raise AttemptFenced("Cancelled or completed attempt cannot be submitted")
            return self._public(self._row(attempt_id))

    def worker_token(self, attempt_id):
        """Only the controller's Secret creation path may use this private value."""
        with self.lock:
            return self._row(attempt_id)["worker_token"]

    def freeze_manifest(self, attempt_id, manifest):
        encoded, digest = canonical_json(manifest).decode(), document_digest(manifest)
        with self.transaction():
            row = self._row(attempt_id)
            if row["job_manifest_sha256"] not in {None, digest}:
                raise AttemptConflict("Submitted Kubernetes manifest cannot change")
            self.db.execute("UPDATE remote_attempts SET job_manifest=?,job_manifest_sha256=? WHERE attempt_id=?",
                            (encoded, digest, attempt_id))

    def manifest(self, attempt_id):
        with self.lock:
            row = self._row(attempt_id)
            if row["job_manifest"] is None:
                return None
            value = json.loads(row["job_manifest"])
            if document_digest(value) != row["job_manifest_sha256"]:
                raise AttemptFenced("Persisted Kubernetes manifest digest changed")
            return value

    def bind_job(self, attempt_id, uid):
        if not isinstance(uid, str) or not uid:
            raise ValueError("Kubernetes Job UID is required")
        with self.transaction():
            row = self._row(attempt_id)
            if row["job_uid"] not in {None, uid}:
                raise AttemptFenced("Deterministic Job name was reused with a different UID")
            if row["cleanup_complete"]:
                raise AttemptFenced("Reclaimed attempt cannot acquire another Job")
            state = "submitted" if row["state"] in {"prepared", "submitting"} else row["state"]
            self.db.execute("UPDATE remote_attempts SET job_uid=?,state=? WHERE attempt_id=?", (uid, state, attempt_id))
            return self._public(self._row(attempt_id))

    @staticmethod
    def _authenticate(row, fencing_token, token, pod_uid=None):
        token = token if isinstance(token, str) else ""
        if (type(fencing_token) is not int or row["fencing_token"] != fencing_token
                or not secrets.compare_digest(row["worker_token_sha256"], hashlib.sha256(token.encode()).hexdigest())
                or (pod_uid is not None and row["pod_uid"] != pod_uid)):
            raise AttemptFenced("Worker attempt authentication or fencing identity differs")

    def authenticate(self, attempt_id, *, fencing_token, token, pod_uid=None):
        with self.lock:
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token, pod_uid)
            return self._public(row)

    def _assert_latest(self, row):
        latest = self.db.execute("SELECT MAX(fencing_token) FROM remote_attempts WHERE scope=? AND run_id=?",
                                 (row["scope"], row["run_id"])).fetchone()[0]
        if latest != row["fencing_token"]:
            raise AttemptFenced("Worker belongs to a superseded execution attempt")

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        canonical_json(evidence)
        if not isinstance(pod_uid, str) or not pod_uid:
            raise ValueError("Worker Pod UID is required")
        with self.transaction():
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token)
            if (row["state"] not in {"submitted", "running"} or row["cancelled_at"] is not None
                    or row["cleanup_complete"] or not row["job_uid"]):
                raise AttemptFenced("Attempt is no longer authorized to start work")
            if row["pod_uid"] not in {None, pod_uid}:
                raise AttemptFenced("Another Pod already owns this attempt; replacement execution is forbidden")
            if row["pod_uid"] == pod_uid:
                if row["bootstrap"] != canonical_json(evidence).decode():
                    raise AttemptFenced("Worker replay changed its bootstrap evidence")
                return self._public(row)
            self.db.execute("""UPDATE remote_attempts SET pod_uid=?,state='running',started_at=?,
                heartbeat_at=?,bootstrap=?,pending_reason=NULL WHERE attempt_id=?""",
                (pod_uid, _now(), _now(), canonical_json(evidence).decode(), attempt_id))
            return self._public(self._row(attempt_id))

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        if evidence is not None and not isinstance(evidence, dict):
            raise ValueError("Worker progress evidence must be an object")
        encoded = canonical_json(evidence).decode() if evidence is not None else None
        with self.transaction():
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token, pod_uid)
            self.db.execute("UPDATE remote_attempts SET heartbeat_at=?,progress=COALESCE(?,progress) WHERE attempt_id=?",
                            (_now(), encoded, attempt_id))
            value = self._public(self._row(attempt_id))
            value["cancel_requested"] = value["state"] != "running" or value["cleanup_complete"]
            return value

    def publish(self, attempt_id, *, fencing_token, pod_uid, token, result):
        if not isinstance(result, dict):
            raise ValueError("Worker result must be an object")
        if result.get("cleanup_complete") is not True:
            raise ValueError("Worker must reclaim its task descendants before result publication")
        encoded = canonical_json(result).decode()
        digest = document_digest(result)
        state = {"succeeded": "succeeded", "completed": "succeeded", "failed": "failed",
                 "cancelled": "cancelled"}.get(result.get("status"))
        if state is None:
            raise ValueError("Worker result requires a terminal status")
        with self.transaction():
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token, pod_uid)
            if row["cancelled_at"] is not None:
                raise AttemptFenced("Cancelled attempt cannot publish a late result")
            if row["result_sha256"] is not None:
                if row["result_sha256"] != digest:
                    raise AttemptFenced("Attempt already published a different immutable result")
                return self._public(row)
            if row["state"] != "running" or row["cleanup_complete"]:
                raise AttemptFenced("Attempt no longer owns result publication")
            self.db.execute("""UPDATE remote_attempts SET state=?,result=?,result_sha256=?,finished_at=?
                WHERE attempt_id=?""", (state, encoded, digest, _now(), attempt_id))
            return self._public(self._row(attempt_id))

    def cancel(self, attempt_id):
        with self.transaction():
            row = self._row(attempt_id)
            # submission_started is durable before any Kubernetes object can
            # be created. Only that never-submitted state proves local cleanup;
            # an absent Job/UID after a possibly accepted CREATE proves nothing.
            if (row["state"] in {"prepared", "cancelling"} and row["submitted_at"] is None
                    and row["job_uid"] is None and row["pod_uid"] is None
                    and not self.db.execute("SELECT 1 FROM remote_pods WHERE attempt_id=?", (attempt_id,)).fetchone()):
                timestamp = _now()
                self.db.execute("""UPDATE remote_attempts SET state='cancelled',
                    cancelled_at=COALESCE(cancelled_at,?), finished_at=COALESCE(finished_at,?),
                    cleanup_complete=1, objects_cleaned=1, cleanup_at=?, pending_reason=NULL
                    WHERE attempt_id=?""", (timestamp, timestamp, timestamp, attempt_id))
            elif row["state"] not in {"succeeded", "failed", "cancelled", "interrupted"}:
                self.db.execute("""UPDATE remote_attempts SET state='cancelling',cancelled_at=COALESCE(cancelled_at,?)
                    WHERE attempt_id=?""", (_now(), attempt_id))
            return self._public(self._row(attempt_id))

    def note(self, attempt_id, *, pending_reason=None, error=None):
        with self.transaction():
            self._row(attempt_id)
            self.db.execute("UPDATE remote_attempts SET pending_reason=?,last_error=COALESCE(?,last_error) WHERE attempt_id=?",
                            ((pending_reason or "")[:2000] or None, (error or "")[:4096] or None, attempt_id))

    def observe_pod(self, attempt_id, pod):
        metadata, status = pod["metadata"], pod.get("status", {})
        uid, name, phase = metadata["uid"], metadata["name"], status.get("phase", "Unknown")
        # The final Pod phase plus container termination is evidence. A mere
        # deletionTimestamp, missing object or NodeNotReady condition is not.
        containers = status.get("containerStatuses", [])
        init_failed = any(type(item.get("state", {}).get("terminated", {}).get("exitCode")) is int
                          and item["state"]["terminated"]["exitCode"] != 0
                          for item in status.get("initContainerStatuses", []))
        never_started = all(not item.get("containerID") and item.get("started") is not True
                            and "running" not in item.get("state", {}) for item in containers)
        terminal = (phase in {"Succeeded", "Failed"}
                    and (all("terminated" in item.get("state", {}) for item in containers)
                         if containers else phase == "Failed"))
        if (phase == "Failed" and init_failed and never_started
                and pod.get("spec", {}).get("restartPolicy") == "Never"):
            terminal = True
        if (status.get("reason") == "NodeLost" or any(item.get("state", {}).get("terminated", {}).get("reason")
                in {"ContainerStatusUnknown", "NodeLost"} for item in containers)):
            terminal = False
        with self.transaction():
            row = self._row(attempt_id)
            if row["pod_uid"] == uid and not containers:
                terminal = False
            previous = self.db.execute("SELECT * FROM remote_pods WHERE attempt_id=? AND uid=?",
                                       (attempt_id, uid)).fetchone()
            if previous and previous["terminal"] and not terminal:
                raise AttemptConflict("Observed terminal Pod regressed to a live phase")
            self.db.execute("""INSERT INTO remote_pods(attempt_id,uid,name,node,phase,terminal,last_seen)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(attempt_id,uid) DO UPDATE SET
                node=excluded.node,phase=excluded.phase,terminal=excluded.terminal,last_seen=excluded.last_seen""",
                (attempt_id, uid, name, pod.get("spec", {}).get("nodeName"), phase, int(terminal), _now()))
        return terminal

    def pods(self, attempt_id):
        with self.lock:
            return [dict(row) for row in self.db.execute("SELECT * FROM remote_pods WHERE attempt_id=?", (attempt_id,))]

    def mark_reclaimed(self, attempt_id, *, failed_reason=None):
        """Call only after Kubernetes reconciliation proves no worker can remain."""
        with self.transaction():
            row = self._row(attempt_id)
            if self.db.execute("SELECT 1 FROM remote_pods WHERE attempt_id=? AND terminal=0", (attempt_id,)).fetchone():
                raise AttemptConflict("A remote Pod lacks confirmed termination")
            if row["pod_uid"] is not None and not self.db.execute(
                    "SELECT 1 FROM remote_pods WHERE attempt_id=? AND uid=? AND terminal=1",
                    (attempt_id, row["pod_uid"])).fetchone():
                raise AttemptConflict("Owning worker Pod lacks confirmed termination")
            state = row["state"]
            if state == "cancelling":
                state = "cancelled"
            elif state not in {"succeeded", "failed", "cancelled", "interrupted"}:
                state = "failed"
                failed_reason = failed_reason or row["last_error"] or "Worker exited without publishing a fenced result"
            self.db.execute("""UPDATE remote_attempts SET state=?,cleanup_complete=1,cleanup_at=?,
                finished_at=COALESCE(finished_at,?),last_error=COALESCE(?,last_error),pending_reason=NULL
                WHERE attempt_id=?""", (state, _now(), _now(), failed_reason, attempt_id))
            return self._public(self._row(attempt_id))

    def record_qualification(self, attempt_id, proof):
        """Called after the controller has verified the sealed qualification artifact."""
        with self.transaction():
            row = self._row(attempt_id)
            envelope = json.loads(row["envelope"])
            if (row["state"] != "succeeded" or not row["cleanup_complete"] or row["cancelled_at"]
                    or envelope["handler"] != "service.model_qualification"
                    or envelope["payload"]["invocation"].get("model_id") != proof.get("model_id")
                    or proof.get("profile_sha256") != envelope["profile_sha256"]
                    or proof.get("image_digest") != envelope["image_digest"]
                    or proof.get("real_model_forward") is not True):
                raise AttemptFenced("Only a completed fixed qualification attempt may grant model admission")
            previous = self.db.execute("SELECT * FROM remote_model_qualifications WHERE model_id=?",
                                       (proof["model_id"],)).fetchone()
            if previous is not None and previous["qualification_sha256"] != proof["qualification_sha256"]:
                raise AttemptConflict("A model qualification is immutable; register a new model identity")
            self.db.execute("INSERT OR IGNORE INTO remote_model_qualifications VALUES(?,?,?,?,?,?)",
                (proof["model_id"], attempt_id, proof["qualification_sha256"], proof["profile_sha256"], proof["image_digest"], _now()))

    def mark_objects_cleaned(self, attempt_id):
        with self.transaction():
            if not self._row(attempt_id)["cleanup_complete"]:
                raise AttemptConflict("Live Pod resources cannot be marked cleaned")
            self.db.execute("UPDATE remote_attempts SET objects_cleaned=1,pending_reason=NULL WHERE attempt_id=?",
                            (attempt_id,))

    def verify_qualification(self, model_id, qualification_sha256, *, profile_sha256, image_digest):
        with self.lock:
            row = self.db.execute("SELECT * FROM remote_model_qualifications WHERE model_id=?", (model_id,)).fetchone()
            if (row is None or row["qualification_sha256"] != qualification_sha256
                    or row["profile_sha256"] != profile_sha256 or row["image_digest"] != image_digest):
                raise AttemptFenced("Model has no registered real qualification for this execution image/profile")
            attempt = self._row(row["attempt_id"])
            if attempt["state"] != "succeeded" or not attempt["cleanup_complete"] or attempt["cancelled_at"]:
                raise AttemptFenced("Model qualification attempt is no longer valid")
            return dict(row)

    def record_external_validation(self, attempt_id, model_id, deployment_id, proof_sha256):
        identifier(model_id, "external model")
        identifier(deployment_id, "external deployment")
        if not isinstance(proof_sha256, str) or len(proof_sha256) != 64 or any(char not in "0123456789abcdef" for char in proof_sha256):
            raise ValueError("External validation proof must have a SHA-256 content identity")
        with self.transaction():
            row = self._row(attempt_id)
            envelope = json.loads(row["envelope"])
            if (row["state"] != "succeeded" or not row["cleanup_complete"] or row["cancelled_at"]
                    or envelope["handler"] != "service.external_validation"):
                raise AttemptFenced("External admission requires a completed fixed managed-validation attempt")
            self._assert_latest(row)
            previous = self.db.execute("SELECT * FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                                       (model_id, deployment_id)).fetchone()
            if previous is not None:
                old = self._row(previous["attempt_id"])
                if old["fencing_token"] > row["fencing_token"] or (old["fencing_token"] == row["fencing_token"]
                        and previous["proof_sha256"] != proof_sha256):
                    raise AttemptFenced("External validation cannot replace a newer or immutable admission proof")
            self.db.execute("""INSERT INTO remote_external_validations VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(model_id,deployment_id) DO UPDATE SET proof_sha256=excluded.proof_sha256,
                attempt_id=excluded.attempt_id,profile_sha256=excluded.profile_sha256,
                image_digest=excluded.image_digest,created_at=excluded.created_at""",
                (model_id, deployment_id, proof_sha256, attempt_id, envelope["profile_sha256"], envelope["image_digest"], _now()))

    def revoke_external_validation(self, model_id, deployment_id):
        """Revoke admission after a failed revalidation; keep attempt history."""
        identifier(model_id, "external model")
        identifier(deployment_id, "external deployment")
        with self.transaction():
            self.db.execute("DELETE FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                            (model_id, deployment_id))

    def verify_external_validation(self, model_id, deployment_id, proof_sha256, *, profile_sha256, image_digest):
        with self.lock:
            row = self.db.execute("SELECT * FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                                   (model_id, deployment_id)).fetchone()
            if (row is None or row["proof_sha256"] != proof_sha256 or row["profile_sha256"] != profile_sha256
                    or row["image_digest"] != image_digest):
                raise AttemptFenced("External model has no registered managed validation for this image/profile")
            source = self._row(row["attempt_id"])
            if source["state"] != "succeeded" or not source["cleanup_complete"] or source["cancelled_at"]:
                raise AttemptFenced("External validation source attempt is no longer valid")
            self._assert_latest(source)
            return dict(row)
