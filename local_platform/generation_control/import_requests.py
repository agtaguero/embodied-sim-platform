"""Durable dataset imports for the split PostgreSQL/object-backed workstation."""
from __future__ import annotations

from hashlib import sha256
import logging
import threading
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import AttemptFenced, document_digest
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.execution_errors import ReplicaCacheStateError
from local_platform.native.content import file_digest
from local_platform.persistence.business_queue import BusinessQueue, admission_errors
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.persistence.postgres import connect


class DatasetImports:
    scope = "dataset_import"

    def __init__(self, service):
        self.service = service
        self.runner = RemoteWorkerRunner(service.manager.cluster_execution)
        self.store = self.runner.executor.store
        self.stop = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._run, name="dataset-import-publication", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(30)
            if self.thread.is_alive():
                raise RuntimeError("Dataset import publication has not stopped")

    def submit(self, archive, key):
        if key is not None and not 0 < len(key) <= 128:
            raise HTTPException(422, "导入幂等键须为 1 至 128 个字符")
        request_id = "import-" + (sha256(key.encode()).hexdigest() if key is not None else uuid4().hex)
        checksum = file_digest(archive)
        # Serialize only uploads using this key. Sealing the bytes must not hold
        # the task ledger lock, which serves unrelated submissions and callbacks.
        with connect(self.store.database.credential) as election, election.transaction():
            election.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,917))", (request_id,))
            with self.store.unit_of_work(read_only=True):
                previous = self.store.db.execute(
                    "SELECT archive_sha256 FROM dataset_import_requests WHERE request_id=%s", (request_id,)
                ).fetchone()
            if previous:
                if previous[0] != checksum:
                    raise HTTPException(409, "同一导入幂等键已用于另一份 ZIP")
            else:
                profile, handler, invocation = self.service.import_worker_request(request_id, include_preview=True)
                with admission_errors(), BusinessQueue(self.store).reserve("task:" + self.scope, request_id,
                                   queue_wait_seconds=profile.budget("queue_wait_seconds", None)):
                    request = self.runner.freeze_object_request(handler, invocation, profile, {"archive.zip": archive})
                    with self.store.unit_of_work() as work:
                        receipt = work.tasks.accept("default", "team", document_digest([self.scope, request_id]),
                                                    self.scope, request_id, request)
                        self.store.db.execute("""INSERT INTO dataset_import_requests(request_id,task_id,archive_sha256)
                            VALUES(%s,%s,%s)""", (request_id, receipt["task_id"], checksum))
        return self.get(request_id)

    def get(self, request_id):
        # One snapshot for the phase, optimistic command revision and retry hint.
        # Check attempt reclamation only for terminal, unpublished failures.
        # The command still locks and rechecks the task, publication and quota.
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute("""SELECT i.task_id,i.dataset_id,i.registration_warning,i.error,i.retry_at,
                i.publication_deadline,t.status,t.current_attempt_id,t.stop_reason,t.revision,t.desired_state,
                CASE WHEN i.dataset_id IS NULL AND i.error IS NULL AND t.status IN ('FAILED','CANCELLED','EXPIRED')
                    THEN CASE
                        WHEN EXISTS (SELECT 1 FROM publications p WHERE p.task_id=t.id) THEN 'committed'
                        WHEN EXISTS (SELECT 1 FROM task_attempts a WHERE a.task_id=t.id AND NOT a.reclaimed)
                            OR (t.current_attempt_id IS NOT NULL AND NOT EXISTS (
                                SELECT 1 FROM remote_attempts r WHERE r.attempt_id=t.current_attempt_id
                                    AND r.task_id=t.id AND r.cleanup_complete=1)) THEN 'cleanup'
                        ELSE 'ready' END
                END AS retry_state
                FROM dataset_import_requests i JOIN tasks t ON t.id=i.task_id
                WHERE i.request_id=%s AND t.project_id='default' AND t.scope=%s AND t.source_id=i.request_id""",
                (request_id, self.scope)).fetchone()
        if not row:
            raise HTTPException(404, "导入请求不存在")
        phase = row["status"]
        error = row["error"]
        if row["dataset_id"]:
            phase = "READY"
        elif error or phase in {"FAILED", "EXPIRED", "CANCELLED"}:
            error = error or row["stop_reason"] or phase
            phase = "FAILED"
        elif phase == "SUCCEEDED":
            phase = "FINALIZING"
        action = None
        if phase in {"QUEUED", "STARTING", "RUNNING"} and row["desired_state"] == "RUN":
            action = "cancel"
        elif row["retry_state"] == "ready":
            action = "retry"
        return {"id": request_id, "task_id": row["task_id"], "attempt_id": row["current_attempt_id"],
                "task_status": row["status"], "task_revision": row["revision"], "task_action": action,
                "cleanup_pending": row["retry_state"] == "cleanup",
                "status": phase, "error": error, "dataset_id": row["dataset_id"],
                "data_asset_registration_error": row["registration_warning"], "retry_at": row["retry_at"],
                "publication_deadline": row["publication_deadline"], "status_url": "/api/dataset-imports/" + request_id}

    def preview(self, dataset_id):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute("""SELECT i.preview FROM dataset_import_requests i JOIN tasks t ON i.task_id=t.id
                WHERE i.dataset_id=%s AND t.status='SUCCEEDED' AND t.desired_state='RUN'
                AND t.current_attempt_id=i.preview->>'attempt_id' AND t.project_id='default'""", (dataset_id,)).fetchone()
        return row[0] if row else None

    def _run(self):
        while not self.stop.is_set():
            try:
                self.reconcile()
            except ControllerTermLost:
                return
            except Exception as error:
                logging.getLogger(__name__).warning("Dataset import publication will retry (%s)", type(error).__name__)
            self.stop.wait(0.5)

    def reconcile(self):
        with self.store.unit_of_work(read_only=True):
            rows = self.store.db.execute("""SELECT i.request_id,i.archive_sha256,i.task_id,t.current_attempt_id
                FROM dataset_import_requests i JOIN tasks t ON t.id=i.task_id
                WHERE i.dataset_id IS NULL AND i.error IS NULL AND t.status='SUCCEEDED' AND t.desired_state='RUN'
                AND (i.retry_at IS NULL OR i.retry_at<=clock_timestamp())
                AND t.project_id='default' AND t.scope=%s AND t.source_id=i.request_id
                ORDER BY t.updated_at,t.id LIMIT 32""", (self.scope,)).fetchall()
        for row in rows:
            if self.stop.is_set():
                return
            try:
                self._publish(row)
            except ControllerTermLost:
                raise
            except Exception as error:
                # A transient storage or transport failure on one source must
                # neither block other imports nor consume its sealed worker result.
                logging.getLogger(__name__).warning("Dataset import %s will retry (%s)", row["request_id"], type(error).__name__)
                with self.store.unit_of_work():
                    self.store.db.execute("""UPDATE dataset_import_requests SET
                        publication_deadline=coalesce(publication_deadline,clock_timestamp()+make_interval(secs=>%s)),
                        retry_at=clock_timestamp()+interval '2 seconds',
                        error=CASE WHEN publication_deadline<=clock_timestamp() THEN %s END
                        WHERE task_id=%s AND dataset_id IS NULL AND error IS NULL""",
                        (self.store.finalize_seconds, "数据集发布超时（" + type(error).__name__ + "）", row["task_id"]))

    def _publish(self, row):
        attempt = self.store.get(row["current_attempt_id"])
        handle = RemoteHandle(self.runner, attempt)
        try:
            with self.runner.verify(handle, attempt) as verified:
                manifest = self.service.publish_import(verified, row["archive_sha256"])
                initial = verified.result["value"].get("initial_preview")
                preview = None
                if initial:
                    preview = {"attempt_id": attempt["attempt_id"], "profile_sha256": attempt["envelope"]["profile_sha256"],
                               "content": initial, "sha256": document_digest(initial)}
                with handle.ownership_guard():
                    verified.assert_current()
                    self.store.db.execute("""UPDATE dataset_import_requests SET dataset_id=%s,preview=%s,registration_warning=%s,
                        retry_at=NULL
                        WHERE task_id=%s AND dataset_id IS NULL AND error IS NULL""",
                        (manifest["id"], Jsonb(preview) if preview else None, manifest.get("data_asset_registration_error"),
                         row["task_id"]))
        except ReplicaCacheStateError:
            # The sealed result remains available for retry within its publication deadline.
            raise
        except (AttemptFenced, ValueError, KeyError, HTTPException) as error:
            if isinstance(error, HTTPException) and error.status_code >= 500:
                raise
            with self.store.unit_of_work():
                self.store.db.execute("""UPDATE dataset_import_requests i SET error=%s FROM tasks t
                    WHERE i.task_id=t.id AND i.task_id=%s AND t.current_attempt_id=%s AND t.status='SUCCEEDED'
                    AND i.dataset_id IS NULL AND i.error IS NULL""",
                    ("数据集发布未通过输入、归属或封存校验（" + type(error).__name__ + "）",
                     row["task_id"], row["current_attempt_id"]))
