"""Controller-owned durable attempts; workers access them only through callbacks.

Completion of application work and proof of remote process reclamation are
separate facts. A missing Pod, lost heartbeat or successful DELETE proves none
of the latter. Old attempts remain fenced even after a controller restart.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import uuid

from .models import (SCHEMA, AttemptConflict, AttemptFenced, ClusterUnavailable, ResultConflict, canonical_json,
                     document_digest, identifier, validate_envelope)


class AttemptStore:
    """Fencing, reclamation and qualification rules shared by ledger backends."""

    def __init__(self, directory, *, database=None):
        from .ledger.sqlite_attempts import SQLiteAttemptDatabase

        self.database = database if database is not None else SQLiteAttemptDatabase(directory)
        self.lock = self.database.lock
        self.db = self.database.connection
        self.path = self.database.path
        self.directory = Path(directory).resolve()
        self._active_runs_key, self._active_runs = None, frozenset()
        self._input_operations = set()

    @classmethod
    def from_environment(cls, directory, *, startup_seconds=300, lease_seconds=60, exit_seconds=60, finalize_seconds=600):
        from local_platform.persistence.postgres import credential_path

        credential = credential_path()
        worker_key = os.environ.get("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE")
        if credential is None and worker_key is None:
            return cls(directory)
        if credential is None or not worker_key:
            raise ValueError("The PostgreSQL attempt ledger requires both database and attempt credential files")
        from .ledger.postgres_attempts import PostgresAttemptDatabase
        from .ledger.attempt_store import PostgresAttemptStore
        return PostgresAttemptStore(directory, database=PostgresAttemptDatabase(credential, worker_key),
                                    startup_seconds=startup_seconds, lease_seconds=lease_seconds,
                                    exit_seconds=exit_seconds,finalize_seconds=finalize_seconds)

    @contextmanager
    def transaction(self, *, run=None, attempt_id=None, proof=None):
        """Compose ledger changes on the same connection and commit once at exit."""
        with self.database.transaction(run=run, attempt_id=attempt_id, proof=proof):
            yield self

    def close(self):
        self.database.close()

    def _row(self, attempt_id):
        row = self.database.execute("SELECT * FROM remote_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise KeyError("Remote execution attempt does not exist")
        return row

    @staticmethod
    def _public(row):
        result = {key: row[key] for key in row.keys()
                  if key not in {"worker_token", "worker_token_sha256", "job_manifest", "pending_input"}}
        for key in ("envelope", "result", "bootstrap", "progress"):
            result[key] = json.loads(result[key]) if result[key] is not None else None
        result["cleanup_complete"] = bool(result["cleanup_complete"])
        result["objects_cleaned"] = bool(result["objects_cleaned"])
        return result

    def get(self, attempt_id):
        with self.lock:
            return self._public(self._row(attempt_id))

    def attempt_detail(self, attempt_id):
        return self.get(attempt_id)

    def list(self, *, unreclaimed_only=False):
        with self.lock:
            query = "SELECT * FROM remote_attempts"
            if unreclaimed_only:
                query += " WHERE cleanup_complete=0 OR objects_cleaned=0"
            return [self._public(row) for row in self.database.execute(query + " ORDER BY fencing_token")]

    def latest_for_run(self, scope, run_id):
        with self.lock:
            row = self.database.execute(
                "SELECT * FROM remote_attempts WHERE scope=? AND run_id=? ORDER BY fencing_token DESC LIMIT 1",
                (scope, run_id)).fetchone()
            return self._public(row) if row is not None else None

    def references_input_bundle(self, subdirectory, *, unreclaimed_only=False):
        query = f"SELECT 1 FROM remote_attempts WHERE {self.database.input_subdirectory}=?"
        if unreclaimed_only:
            query += " AND cleanup_complete=0"
        with self.lock:
            return self.database.execute(query + " LIMIT 1", (subdirectory,)).fetchone() is not None

    def unreclaimed_run_ids(self, scope):
        with self.lock:
            # Only the single-owner local backend can cache a set of active Runs.
            version = self.database.cache_version()
            key = (scope, version)
            if version is not None and key == self._active_runs_key:
                return self._active_runs
            runs = frozenset(row[0] for row in self.database.execute(
                "SELECT run_id FROM remote_attempts WHERE scope=? AND cleanup_complete=0", (scope,)))
            if version is not None:
                self._active_runs_key, self._active_runs = key, runs
            return runs

    def create(self, *, scope, run_id, namespace, request, retry=False):
        """Idempotent submission; a retry needs explicit intent and proved cleanup."""
        identifier(scope, "scope")
        identifier(run_id, "run")
        digest = document_digest({"scope": scope, "run_id": run_id, **request})
        with self.transaction(run=(scope, run_id)):
            previous = self.database.execute(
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
            token, stored_token = self.database.issue_token(attempt_id)
            self.database.execute("""INSERT INTO remote_attempts
                (attempt_id,scope,run_id,request_sha256,envelope,namespace,job_name,state,
                 worker_token,worker_token_sha256,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (attempt_id, scope, run_id, digest, "{}", namespace,
                    job_name, "prepared", stored_token, hashlib.sha256(token.encode()).hexdigest(), self.database.now()))
            envelope = {"schema": SCHEMA, "scope": scope, "run_id": run_id, "attempt_id": attempt_id,
                        "fencing_token": self._row(attempt_id)["fencing_token"], "request_sha256": digest, **request}
            validate_envelope(envelope)
            self.database.execute("UPDATE remote_attempts SET envelope=? WHERE attempt_id=?",
                            (canonical_json(envelope).decode(), attempt_id))
            return self._public(self._row(attempt_id))

    def submission_started(self, attempt_id):
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            if row["pending_input"] is not None:
                raise AttemptFenced("Cannot authorize a Job with an unresolved input write")
            if row["state"] == "prepared":
                self.database.execute("UPDATE remote_attempts SET state='submitting',submitted_at=? WHERE attempt_id=?",
                                (self.database.now(), attempt_id))
            elif row["state"] not in {"submitting", "submitted", "running"}:
                raise AttemptFenced("Cancelled or completed attempt cannot be submitted")
            return self._public(self._row(attempt_id))

    def worker_token(self, attempt_id):
        """Only the controller's Secret creation path may use this private value."""
        with self.lock:
            return self.database.recover_token(self._row(attempt_id))

    @contextmanager
    def input_guard(self, attempt_id):
        """Do not let object GC read an empty name while its creation is in flight."""
        with self.lock:
            acquired = attempt_id not in self._input_operations
            if acquired:
                self._input_operations.add(attempt_id)
        try:
            yield acquired
        finally:
            if acquired:
                with self.lock:
                    self._input_operations.remove(attempt_id)

    def begin_input_write(self, attempt_id, kind):
        """Record the one outstanding POST before issuing it, even across process loss."""
        if kind not in {"Secret", "ConfigMap"}:
            raise ValueError("Unexpected execution input kind")
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            if (row["job_manifest_sha256"] is None or row["cancelled_at"] or row["cleanup_complete"]
                    or row["state"] not in {"prepared", "submitting", "submitted", "running"}):
                raise AttemptFenced("A stopped or unfrozen attempt cannot create execution inputs")
            if row["pending_input"] is not None:
                raise ClusterUnavailable(f"Waiting for the previous {row['pending_input']} creation to resolve")
            self.database.execute("UPDATE remote_attempts SET pending_input=? WHERE attempt_id=?", (kind, attempt_id))

    def resolve_input_write(self, attempt_id, kind):
        with self.transaction(attempt_id=attempt_id):
            self.database.execute("UPDATE remote_attempts SET pending_input=NULL WHERE attempt_id=? AND pending_input=?",
                                  (attempt_id, kind))

    def freeze_manifest(self, attempt_id, manifest):
        encoded, digest = canonical_json(manifest).decode(), document_digest(manifest)
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            if (row["state"] not in {"prepared", "submitting", "submitted", "running"}
                    or row["cancelled_at"] or row["cleanup_complete"]):
                raise AttemptFenced("A stopped attempt cannot prepare execution inputs")
            if row["job_manifest_sha256"] not in {None, digest}:
                raise AttemptConflict("Submitted Kubernetes manifest cannot change")
            self.database.execute("UPDATE remote_attempts SET job_manifest=?,job_manifest_sha256=? WHERE attempt_id=?",
                            (encoded, digest, attempt_id))

    @staticmethod
    def uses_input_claim(manifest):
        if manifest is None:
            return False
        return any(volume.get("name") == "execution-inputs" and "volumeClaimTemplate" in volume.get("ephemeral", {})
                   for volume in manifest["spec"]["template"]["spec"].get("volumes", []))

    def manifest(self, attempt_id):
        with self.lock:
            return self._stored_manifest(self._row(attempt_id))

    @staticmethod
    def _stored_manifest(row):
        if row["job_manifest"] is None:
            return None
        value = json.loads(row["job_manifest"])
        if document_digest(value) != row["job_manifest_sha256"]:
            raise AttemptFenced("Persisted Kubernetes manifest digest changed")
        return value

    @staticmethod
    def require_job_submission(attempt):
        if attempt["job_uid"] is None and attempt["submitted_at"] is None:
            raise AttemptFenced("Job creation was not authorized for this attempt")

    def bind_job(self, attempt_id, uid):
        if not isinstance(uid, str) or not uid:
            raise ValueError("Kubernetes Job UID is required")
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            self.require_job_submission(row)
            if row["job_uid"] not in {None, uid}:
                raise AttemptFenced("Deterministic Job name was reused with a different UID")
            if row["cleanup_complete"]:
                raise AttemptFenced("Reclaimed attempt cannot acquire another Job")
            state = "submitted" if row["state"] in {"prepared", "submitting"} else row["state"]
            self.database.execute("UPDATE remote_attempts SET job_uid=?,state=? WHERE attempt_id=?", (uid, state, attempt_id))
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
        latest = self.database.execute("SELECT MAX(fencing_token) FROM remote_attempts WHERE scope=? AND run_id=?",
                                 (row["scope"], row["run_id"])).fetchone()[0]
        if latest != row["fencing_token"]:
            raise AttemptFenced("Worker belongs to a superseded execution attempt")

    @staticmethod
    def _gpu_ids(bootstrap):
        # Both paired directions send their companion's attestation in the
        # same immutable bootstrap. Compare UUIDs across all nodes and roles.
        if not isinstance(bootstrap, dict):
            raise AttemptFenced("Missing worker GPU bootstrap")
        devices = set()
        parts = [bootstrap] + [bootstrap[key] for key in ("policy", "simulator") if key in bootstrap]
        for part in parts:
            visible = part.get("cuda_visible_uuids") if isinstance(part, dict) else None
            if not isinstance(visible, list):
                raise AttemptFenced("Invalid GPU bootstrap")
            for device in visible:
                if (not isinstance(device, str) or not device.startswith("GPU-") or len(device) <= 4
                        or not device.isascii() or not device.isprintable() or " " in device):
                    raise AttemptFenced("Invalid GPU identity")
                devices.add(device.lower())
        return devices

    def _reserve_devices(self, row, evidence):
        devices = self._gpu_ids(evidence)
        if bool(devices) != bool(json.loads(row["envelope"])["requirements"]["gpu_memory_mib"]):
            raise AttemptFenced("GPU bootstrap differs from the reservation")
        if not devices:
            return
        self.database.lock_gpu_grants(devices)
        # Query after acquiring all locks. Publication, cancellation and
        # lease expiry are not proof that the process left the device.
        active = self.database.execute("""SELECT bootstrap FROM remote_attempts
            WHERE cleanup_complete=0 AND pod_uid IS NOT NULL AND attempt_id<>?""", (row["attempt_id"],))
        for other in active:
            if not other["bootstrap"] or devices & self._gpu_ids(json.loads(other["bootstrap"])):
                raise AttemptFenced("GPU reservation conflicts with an unreclaimed attempt")

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        encoded = canonical_json(evidence).decode()
        if not isinstance(pod_uid, str) or not pod_uid:
            raise ValueError("Worker Pod UID is required")
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token)
            if (row["state"] not in {"submitted", "running"} or row["cancelled_at"] is not None
                    or row["cleanup_complete"] or not row["job_uid"]):
                raise AttemptFenced("Attempt is no longer authorized to start work")
            if row["pod_uid"] not in {None, pod_uid}:
                raise AttemptFenced("Another Pod already owns this attempt; replacement execution is forbidden")
            if row["pod_uid"] == pod_uid:
                if row["bootstrap"] != encoded:
                    raise AttemptFenced("Worker replay changed its bootstrap evidence")
                return self._public(row)
            self._reserve_devices(row, json.loads(encoded))
            self.database.execute("""UPDATE remote_attempts SET pod_uid=?,state='running',started_at=?,
                heartbeat_at=?,bootstrap=?,pending_reason=NULL WHERE attempt_id=?""",
                (pod_uid, self.database.now(), self.database.now(), encoded, attempt_id))
            return self._public(self._row(attempt_id))

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        if evidence is not None and not isinstance(evidence, dict):
            raise ValueError("Worker progress evidence must be an object")
        encoded = canonical_json(evidence).decode() if evidence is not None else None
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token, pod_uid)
            self.database.execute("UPDATE remote_attempts SET heartbeat_at=?,progress=COALESCE(?,progress) WHERE attempt_id=?",
                            (self.database.now(), encoded, attempt_id))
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
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            self._assert_latest(row)
            self._authenticate(row, fencing_token, token, pod_uid)
            if row["cancelled_at"] is not None:
                raise AttemptFenced("Cancelled attempt cannot publish a late result")
            if row["result_sha256"] is not None:
                if row["result_sha256"] != digest:
                    raise ResultConflict("Attempt already published a different immutable result")
                return self._public(row)
            if row["state"] != "running" or row["cleanup_complete"]:
                raise AttemptFenced("Attempt no longer owns result publication")
            if "bootstrap" in result or self._gpu_ids(json.loads(row["bootstrap"])):
                if canonical_json(result.get("bootstrap")).decode() != row["bootstrap"]:
                    raise AttemptFenced("Result bootstrap differs from the granted worker evidence")
            self.database.execute("""UPDATE remote_attempts SET state=?,result=?,result_sha256=?,finished_at=?
                WHERE attempt_id=?""", (state, encoded, digest, self.database.now(), attempt_id))
            return self._public(self._row(attempt_id))

    def _job_unissued(self, row):
        return (row["state"] in {"prepared", "cancelling"} and row["submitted_at"] is None
                and row["job_uid"] is None and row["pod_uid"] is None
                and not self.database.execute("SELECT 1 FROM remote_pods WHERE attempt_id=?",
                                              (row["attempt_id"],)).fetchone())

    def cancel(self, attempt_id):
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            # The frozen manifest precedes input writes. Only the later durable
            # submission marker authorizes Job CREATE. A 404 never clears it.
            if self._job_unissued(row):
                timestamp = self.database.now()
                no_inputs = int(row["job_manifest_sha256"] is None)
                self.database.execute("""UPDATE remote_attempts SET state='cancelled',
                    cancelled_at=COALESCE(cancelled_at,?), finished_at=COALESCE(finished_at,?),
                    cleanup_complete=1, objects_cleaned=?, cleanup_at=?, pending_reason=NULL
                    WHERE attempt_id=?""", (timestamp, timestamp, no_inputs, timestamp, attempt_id))
            elif row["state"] not in {"succeeded", "failed", "cancelled", "interrupted"}:
                self.database.execute("""UPDATE remote_attempts SET state='cancelling',cancelled_at=COALESCE(cancelled_at,?)
                    WHERE attempt_id=?""", (self.database.now(), attempt_id))
            return self._public(self._row(attempt_id))

    def note(self, attempt_id, *, pending_reason=None, error=None):
        with self.transaction(attempt_id=attempt_id):
            self._row(attempt_id)
            self.database.execute("UPDATE remote_attempts SET pending_reason=?,last_error=COALESCE(?,last_error) WHERE attempt_id=?",
                            ((pending_reason or "")[:2000] or None, (error or "")[:4096] or None, attempt_id))

    @staticmethod
    def _requires_exit(row, previous, pod):
        """Never let a later incomplete observation erase evidence for this Pod UID."""
        if row["pod_uid"] == pod["metadata"]["uid"]:
            return True
        if previous:
            # Older ledgers retained only the most recent phase. An unresolved
            # observation from that period cannot prove a Pod never ran.
            flag = previous["requires_exit"]
            if flag or (flag is None and not previous["terminal"]):
                return True
        status = pod.get("status", {})
        if (status.get("phase") in {"Running", "Succeeded"}
                or status.get("reason") in {"NodeLost", "ContainerStatusUnknown"}):
            return True
        return any(
            item.get("containerID") or item.get("started") is True or item.get("ready") is True
            or item.get("lastState") or item.get("restartCount")
            or "running" in item.get("state", {}) or "terminated" in item.get("state", {})
            for item in status.get("containerStatuses", [])
        )

    def _confirmed_exit(self, row, requires_exit, pod):
        metadata, status, spec = pod["metadata"], pod.get("status", {}), pod.get("spec", {})
        phase = status.get("phase")
        if phase not in {"Failed", "Succeeded"}:
            return False
        containers = status.get("containerStatuses", [])
        initializers = status.get("initContainerStatuses", [])
        unknown = {"ContainerStatusUnknown", "NodeLost"}
        # Debug containers can be appended to the Pod after admission. Require
        # their own exit records even when the application never started.
        debug = spec.get("ephemeralContainers", [])
        observed = status.get("ephemeralContainerStatuses", [])
        if debug or observed:
            if (not isinstance(debug, list) or not isinstance(observed, list)
                    or any(not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"]
                           for c in (*debug, *observed))):
                return False
            names = {c["name"] for c in debug}
            if len(names) != len(debug) or len(observed) != len(names) or {c["name"] for c in observed} != names:
                return False
            for item in observed:
                state = item.get("state")
                if not isinstance(state, dict) or set(state) != {"terminated"}:
                    return False
                exit_state = state["terminated"]
                if (not isinstance(exit_state, dict) or type(exit_state.get("exitCode")) is not int
                        or exit_state.get("reason") in unknown):
                    return False
        reason = status.get("reason", "")
        if reason in unknown or any(item.get("state", {}).get("terminated", {}).get("reason") in unknown
                                    or "running" in item.get("state", {}) for item in (*initializers, *containers)):
            return False
        if containers and all(type(c.get("state", {}).get("terminated", {}).get("exitCode")) is int
                              for c in containers):
            # A partial observation must never shrink the frozen job's container set.
            expected = {c["name"] for c in spec.get("containers", [])}
            manifest = self._stored_manifest(row)
            if manifest:
                expected.update(c["name"] for c in manifest["spec"]["template"]["spec"]["containers"])
            if len(expected) > 1:
                return len(containers) == len(expected) and {c.get("name") for c in containers} == expected
            return len(containers) == 1 and (not expected or containers[0].get("name") in {None, *expected})

        # Only unstarted Pods may be reclaimed without observing every exit.
        if phase != "Failed" or requires_exit:
            return False
        if initializers:
            failed = any(type(c.get("state", {}).get("terminated", {}).get("exitCode")) is int
                         and c["state"]["terminated"]["exitCode"] != 0 for c in initializers)
            return (spec.get("restartPolicy") == "Never" and failed
                    and all(c.get("state", {}).get("waiting", {}).get("reason") == "PodInitializing"
                            for c in containers))
        if containers:
            return False
        if spec.get("nodeName"):
            return reason == "UnexpectedAdmissionError" or reason.startswith("OutOf")
        return bool(metadata.get("deletionTimestamp") and not status.get("startTime")
                    and any(c.get("type") == "PodScheduled" and c.get("status") == "False"
                            and c.get("reason") == "Unschedulable" for c in status.get("conditions", [])))

    @staticmethod
    def _paired_owner(row, uid):
        from .profile_v2 import paired_topology

        return (uid is not None and uid == row["pod_uid"] and not row["cleanup_complete"]
                and row["state"] in {"running", "succeeded"}
                and paired_topology(json.loads(row["envelope"])) is not None)

    def observe_pod(self, attempt_id, pod, *, eligible=False):
        metadata, status = pod["metadata"], pod.get("status", {})
        uid, name, phase = metadata["uid"], metadata["name"], status.get("phase", "Unknown")
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            previous = self.database.execute("SELECT * FROM remote_pods WHERE attempt_id=? AND uid=?",
                                       (attempt_id, uid)).fetchone()
            requires_exit = self._requires_exit(row, previous, pod)
            terminal = self._confirmed_exit(row, requires_exit, pod)
            if previous and previous["terminal"] and not terminal:
                raise AttemptConflict("Observed terminal Pod regressed to a live phase")
            if terminal and self._paired_owner(row, uid):
                # Persist the veto before dropping the Pod finalizer. A successful candidate stays
                # immutable for diagnosis, but neither a late callback nor Pod GC can promote it.
                exits = status["containerStatuses"]
                if phase != "Succeeded" or any(c["state"]["terminated"]["exitCode"] != 0 for c in exits):
                    self.database.execute(
                        """UPDATE remote_attempts SET state='failed',last_error=?,finished_at=COALESCE(finished_at,?)
                           WHERE attempt_id=?""",
                        ("Owning paired Pod did not finish successfully", self.database.now(), attempt_id),
                    )
            self.database.execute("""INSERT INTO remote_pods(attempt_id,uid,name,node,phase,terminal,requires_exit,last_seen)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(attempt_id,uid) DO UPDATE SET
                node=excluded.node,phase=excluded.phase,terminal=excluded.terminal,
                requires_exit=excluded.requires_exit,last_seen=excluded.last_seen""",
                (attempt_id, uid, name, pod.get("spec", {}).get("nodeName"), phase, int(terminal),
                 int(requires_exit), self.database.now()))
        return terminal

    def expire_pod_observation(self, attempt_id, pod_uid):
        """The single-owner ledger checks live Pod placement without caching eligibility."""

    def pods(self, attempt_id):
        with self.lock:
            return [dict(row) for row in self.database.execute("SELECT * FROM remote_pods WHERE attempt_id=?", (attempt_id,))]

    def mark_reclaimed(self, attempt_id, *, failed_reason=None):
        """Call only after Kubernetes reconciliation proves no worker can remain."""
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            if self.database.execute("SELECT 1 FROM remote_pods WHERE attempt_id=? AND terminal=0", (attempt_id,)).fetchone():
                raise AttemptConflict("A remote Pod lacks confirmed termination")
            state = row["state"]
            if row["pod_uid"] is not None:
                owner = self.database.execute(
                    "SELECT phase FROM remote_pods WHERE attempt_id=? AND uid=? AND terminal=1",
                    (attempt_id, row["pod_uid"])).fetchone()
                if not owner:
                    raise AttemptConflict("Owning worker Pod lacks confirmed termination")
                # An older controller may have persisted the terminal phase and already released the Pod.
                if self._paired_owner(row, row["pod_uid"]) and owner[0] != "Succeeded":
                    state = "failed"
                    failed_reason = failed_reason or row["last_error"] or "Owning paired Pod did not finish successfully"
            if state == "cancelling":
                state = "cancelled"
            elif state not in {"succeeded", "failed", "cancelled", "interrupted"}:
                state = "failed"
                failed_reason = failed_reason or row["last_error"] or "Worker exited without publishing a fenced result"
            self.database.execute("""UPDATE remote_attempts SET state=?,cleanup_complete=1,cleanup_at=?,
                finished_at=COALESCE(finished_at,?),last_error=COALESCE(?,last_error),pending_reason=NULL
                WHERE attempt_id=?""", (state, self.database.now(), self.database.now(), failed_reason, attempt_id))
            return self._public(self._row(attempt_id))

    def qualification_record(self, model_id):
        with self.lock:
            row = self.database.execute("SELECT * FROM remote_model_qualifications WHERE model_id=?", (model_id,)).fetchone()
            return dict(row) if row is not None else None

    def record_qualification(self, attempt_id, proof, *, predecessor=None):
        """Called after the controller has verified the sealed qualification artifact."""
        with self.transaction(attempt_id=attempt_id, proof=("model", proof.get("model_id"))):
            row = self._row(attempt_id)
            envelope = json.loads(row["envelope"])
            if (row["state"] != "succeeded" or not row["cleanup_complete"] or row["cancelled_at"]
                    or envelope["handler"] != "service.model_qualification"
                    or envelope["payload"]["invocation"].get("model_id") != proof.get("model_id")
                    or proof.get("profile_sha256") != envelope["profile_sha256"]
                    or proof.get("image_digest") != envelope["image_digest"]
                    or proof.get("real_model_forward") is not True):
                raise AttemptFenced("Only a completed fixed qualification attempt may grant model admission")
            model_id = proof["model_id"]
            previous = self.qualification_record(model_id)
            values = (attempt_id, proof["qualification_sha256"], proof["profile_sha256"], proof["image_digest"],
                      self.database.now())
            if previous is None:
                if predecessor is not None:
                    raise AttemptConflict("Previous qualification is missing")
                self.database.execute("INSERT INTO remote_model_qualifications VALUES(?,?,?,?,?,?)", (model_id, *values))
            elif previous["qualification_sha256"] != proof["qualification_sha256"]:
                if previous["attempt_id"] != predecessor:
                    raise AttemptConflict("Model qualification belongs to a different attempt")
                # Only an explicitly requested later round can replace the active pointer.
                # Both completed attempts and their sealed output revisions remain immutable.
                earlier = self._row(predecessor)
                first = "qualification-" + model_id
                prefix = first + "-round-"
                old_round = "1" if earlier["run_id"] == first else earlier["run_id"].removeprefix(prefix)
                new_round = row["run_id"].removeprefix(prefix)
                if (earlier["scope"] != row["scope"] or not (earlier["run_id"] == first or earlier["run_id"].startswith(prefix))
                        or not row["run_id"].startswith(prefix)
                        or not old_round.isdecimal() or not new_round.isdecimal() or int(new_round) <= int(old_round)):
                    raise AttemptFenced("Model qualification requires a later round on the same registered model")
                self.database.execute("""UPDATE remote_model_qualifications SET attempt_id=?,qualification_sha256=?,
                    profile_sha256=?,image_digest=?,created_at=? WHERE model_id=? AND attempt_id=?""",
                    (*values, model_id, predecessor))

    def mark_objects_cleaned(self, attempt_id):
        with self.transaction(attempt_id=attempt_id):
            row = self._row(attempt_id)
            if not row["cleanup_complete"]:
                raise AttemptConflict("Live Pod resources cannot be marked cleaned")
            if row["pending_input"] is not None:
                reason = f"Object cleanup pending: {row['pending_input']} creation outcome unknown"
                self.database.execute("UPDATE remote_attempts SET pending_reason=? WHERE attempt_id=?",
                                      (reason, attempt_id))
                return False
            self.database.execute("UPDATE remote_attempts SET objects_cleaned=1,pending_reason=NULL WHERE attempt_id=?",
                                  (attempt_id,))
            return True

    def verify_qualification(self, model_id, qualification_sha256, *, profile_sha256, image_digest):
        with self.lock:
            row = self.qualification_record(model_id)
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
        with self.transaction(attempt_id=attempt_id, proof=("external", model_id, deployment_id)):
            row = self._row(attempt_id)
            envelope = json.loads(row["envelope"])
            if (row["state"] != "succeeded" or not row["cleanup_complete"] or row["cancelled_at"]
                    or envelope["handler"] != "service.external_validation"):
                raise AttemptFenced("External admission requires a completed fixed managed-validation attempt")
            self._assert_latest(row)
            previous = self.database.execute("SELECT * FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                                       (model_id, deployment_id)).fetchone()
            if previous is not None:
                old = self._row(previous["attempt_id"])
                if old["fencing_token"] > row["fencing_token"] or (old["fencing_token"] == row["fencing_token"]
                        and previous["proof_sha256"] != proof_sha256):
                    raise AttemptFenced("External validation cannot replace a newer or immutable admission proof")
            self.database.execute("""INSERT INTO remote_external_validations VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(model_id,deployment_id) DO UPDATE SET proof_sha256=excluded.proof_sha256,
                attempt_id=excluded.attempt_id,profile_sha256=excluded.profile_sha256,
                image_digest=excluded.image_digest,created_at=excluded.created_at""",
                (model_id, deployment_id, proof_sha256, attempt_id, envelope["profile_sha256"], envelope["image_digest"], self.database.now()))

    def revoke_external_validation(self, model_id, deployment_id):
        """Revoke admission after a failed revalidation; keep attempt history."""
        identifier(model_id, "external model")
        identifier(deployment_id, "external deployment")
        with self.transaction(proof=("external", model_id, deployment_id)):
            self.database.execute("DELETE FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                            (model_id, deployment_id))

    def verify_external_validation(self, model_id, deployment_id, proof_sha256, *, profile_sha256, image_digest):
        with self.lock:
            row = self.database.execute("SELECT * FROM remote_external_validations WHERE model_id=? AND deployment_id=?",
                                   (model_id, deployment_id)).fetchone()
            if (row is None or row["proof_sha256"] != proof_sha256 or row["profile_sha256"] != profile_sha256
                    or row["image_digest"] != image_digest):
                raise AttemptFenced("External model has no registered managed validation for this image/profile")
            source = self._row(row["attempt_id"])
            if source["state"] != "succeeded" or not source["cleanup_complete"] or source["cancelled_at"]:
                raise AttemptFenced("External validation source attempt is no longer valid")
            self._assert_latest(source)
            return dict(row)
