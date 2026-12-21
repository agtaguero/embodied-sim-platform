"""Admission and committed result reads for HTTP processes without Kubernetes credentials."""

from __future__ import annotations

import re
import time

from fastapi import HTTPException

from local_platform.cluster_execution.models import AttemptFenced, ClusterExecutionError, document_digest
from local_platform.cluster_execution.protocol import AttemptProtocol


class PublicDispatch(AttemptProtocol):
    reads_published_only = True

    def submit(self, scope, run_id, *, handler, payload, profile_id):
        request = self.frozen_request(handler=handler, payload=payload, profile_id=profile_id)
        receipt = self.store.accept_task(scope, run_id, document_digest([scope, run_id]), request)
        while True:
            with self.store.unit_of_work(read_only=True) as work:
                task = work.tasks.get(receipt["task_id"])
                if task["current_attempt_id"]:
                    attempt = self.store.get(task["current_attempt_id"])
                    if attempt["job_uid"] or attempt["cleanup_complete"]:
                        return attempt
                if task["status"] in {"FAILED", "EXPIRED", "CANCELLED", "RECOVERY_REQUIRED"}:
                    raise ClusterExecutionError(task["stop_reason"] or "Remote submission did not complete")
            time.sleep(.25)

    def snapshot(self):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute("SELECT inventory,observed_at FROM cluster_observations WHERE namespace=%s",
                                        (self.configuration.namespace,)).fetchone()
        observation = row["inventory"] if row else {"nodes": [], "node_inventory_error": "尚无编排器节点观测"}
        return {**self.configured_snapshot(), **observation, "observed_at": row["observed_at"] if row else None}

    def cancel(self, attempt_id):
        with self.store.unit_of_work() as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["current_attempt_id"] != attempt_id:
                raise AttemptFenced("Cancellation belongs to a superseded attempt")
            if task["desired_state"] == "RUN" and task["status"] in {"STARTING", "RUNNING", "FINALIZING"}:
                self.store.request_cancel(
                    task["id"], project=task["project_id"], actor="team", key="cancel-attempt:" + attempt_id,
                    expected_revision=task["revision"], orchestrated_stop=True,
                )
            return self.store.get(attempt_id)

    def wait(self, attempt_id, *, timeout=None, cancelled=None, poll_seconds=.25):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            cancel_requested = cancelled is not None and cancelled()
            if cancel_requested:
                self.cancel(attempt_id)
            with self.store.unit_of_work(read_only=True) as work:
                attempt = self.store.get(attempt_id)
                task = work.tasks.for_attempt(attempt_id, lock=False)
                if task["current_attempt_id"] != attempt_id:
                    raise AttemptFenced("Remote attempt has been superseded")
                failure_ref = (attempt.get("result") or {}).get("artifact_ref")
                if attempt["cleanup_complete"] and task["status"] == "FAILED":
                    if not failure_ref or attempt["cancelled_at"] or self.store.failure_diagnostic(attempt_id):
                        return attempt
                    if cancel_requested:
                        raise ClusterExecutionError("Cancelled while waiting for verified failure diagnostics")
                    # The current result has already stopped. A reader's lifetime must not
                    # depend on future repairs to its diagnostic artifact or replica cache.
                    if self.store.db.execute(
                        """SELECT coalesce(finalize_deadline_at, updated_at + make_interval(secs=>%s))
                           <= clock_timestamp() FROM tasks WHERE id=%s""",
                        (self.configuration.finalize_seconds, task["id"]),
                    ).fetchone()[0]:
                        raise ClusterExecutionError("Failure diagnostic was not verified before the finalization deadline")
                if attempt["cleanup_complete"] and (
                    task["status"] in {"EXPIRED", "CANCELLED"} or task["status"] == "SUCCEEDED" and self.store.db.execute(
                        "SELECT 1 FROM publications WHERE task_id=%s AND attempt_id=%s AND result_slot='execution-output'",
                        (task["id"], attempt_id),
                    ).fetchone()
                ):
                    return attempt
                if task["status"] == "RECOVERY_REQUIRED" and task["stop_reason"] not in {
                    "STOP_AFTER_COMPLETE", "FINALIZE_DEADLINE"
                }:
                    raise ClusterExecutionError(task["stop_reason"] or "Remote task requires recovery")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for the orchestrator to finalize this attempt")
            time.sleep(poll_seconds)


class PublicCapacity:
    """Read the shared admission budget without claiming a local or cluster worker."""
    public_admission = True

    def __init__(self, cluster):
        self.cluster_execution = cluster
        self.store = cluster.executor.store

    def check_writable(self):
        with self.store.unit_of_work(read_only=True):
            state = self.store.db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone()
            if not state or state[0] != "ACTIVE":
                raise HTTPException(503, "领域写入已冻结")

    def snapshot(self):
        with self.store.unit_of_work(read_only=True):
            storage_ok = self.store.db.execute("SELECT storage_admission_open()").fetchone()[0]
            limits = self.store.db.execute(
                "SELECT category,name,capacity,queued,accepting,queue_wait_seconds FROM queue_limits "
                "WHERE category='global' OR (category='project' AND name='default') ORDER BY category"
            ).fetchall()
            pools = self.store.db.execute("SELECT id,active_capacity FROM execution_pools ORDER BY id").fetchall()
            active = self.store.db.execute(
                "SELECT t.id AS task_id,t.scope,t.source_id AS run_id,r.attempt_id,r.state FROM tasks t "
                "JOIN task_attempts a ON a.task_id=t.id JOIN remote_attempts r USING(attempt_id) "
                "WHERE t.project_id='default' AND NOT a.reclaimed ORDER BY t.created_at,t.id"
            ).fetchall()
            waiting = self.store.db.execute(
                """SELECT * FROM (
                     SELECT id AS task_id,scope,source_id AS run_id,queue_deadline_at FROM tasks
                     WHERE project_id='default' AND status='QUEUED'
                     UNION ALL SELECT NULL,lane,source_id,queue_deadline_at FROM business_work
                     WHERE project_id='default' AND state='QUEUED' AND charged
                   ) entries ORDER BY queue_deadline_at,scope,run_id LIMIT 100"""
            ).fetchall()
        accepting = storage_ok and len(limits) == 2 and all(row["accepting"] for row in limits)
        reason = None if accepting else ("ADMISSION_PAUSED" if storage_ok else "STORAGE_ADMISSION_PAUSED")
        queued = next((row["queued"] for row in limits if row["category"] == "project"), 0)
        return {"schema_version": "cluster-admission.v1", "budget_scope": "cluster_queue", "local_only": False,
                "status": "ready" if accepting else "paused", "accepting": accepting, "pause_reason": reason,
                "queue_limits": limits,
                "pools": pools, "waiting": waiting, "active": active, "active_count": len(active), "waiting_count": queued,
                "cpu_slots": None, "task_cpu_slots": None, "gpu_devices": []}

    def configure(self, *args, **kwargs):
        raise HTTPException(409, "集群容量由部署配置和持久队列管理")

    def assert_owner(self):
        raise HTTPException(503, "执行所有权仅由编排服务持有")

    def claim(self, *args, **kwargs):
        self.assert_owner()


def serialize_domain_commands(app, credential):
    """Serialize the admission phase of keyed legacy operations across API processes."""
    import psycopg

    @app.middleware("http")
    async def serialized(request, call_next):
        path = request.url.path
        key = request.headers.get("idempotency-key")
        if (request.method != "POST" or not path.startswith("/api/") or path.startswith("/api/v2/")
                or not key or len(key) > 128):
            return await call_next(request)
        capture = getattr(request.app.state, "capture", None)
        if getattr(capture, "durable_commands", False) and re.fullmatch(
                r"/api/(?:capture-requests|capture-sessions(?:/composed-initial-state|/[^/]+/(?:input|heartbeat|finish|cancel))?)", path):
            # CaptureRequests commits admission under its own key or session lock before polling.
            return await call_next(request)
        async with await psycopg.AsyncConnection.connect(credential.read_text().strip()) as db:
            # One session per command, independent of the worker-callback ledger connection.
            # The existing endpoint still decides whether the same key/body replays or conflicts.
            await db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,6152))", (key,))
            return await call_next(request)
