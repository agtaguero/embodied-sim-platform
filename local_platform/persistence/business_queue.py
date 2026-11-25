"""Durable admission for domain dispatch and staging in the PostgreSQL execution backend."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from local_platform.execution_errors import AttemptConflict, AttemptFenced

class ControllerDetached(BaseException):
    """Stop a controller thread without recording failure or cancelling its durable remote work."""


def detaching(capacity):
    return getattr(getattr(capacity, "cluster_execution", None), "detaching", False) is True


_work = ContextVar("executing_business_work", default=None)
_owner = ContextVar("business_dispatch_owner", default=None)
_reservation = ContextVar("input_reservation", default=None)


def notify_submission(queue, identifier, capacity):
    # A public API replica has no dispatch thread. The domain transaction already
    # notified its durable consumer by inserting the business_work row.
    if getattr(capacity, "public_admission", False) is not True:
        queue.put(identifier)


def with_dispatch_receipt(value, capacity, lane):
    if getattr(capacity, "public_admission", False) is not True:
        return value
    try:
        work = BusinessQueue(capacity.store).read(lane, value["id"])["rounds"][-1]
    except KeyError:
        return value
    tasks = [row["task_id"] for row in work["tasks"]]
    return {**value, "dispatch": {"work_id": work["id"], "state": work["state"], "reason": work["reason"],
            "queue_deadline_at": work["queue_deadline_at"], "task_ids": tasks},
            **({"execution_task_id": tasks[0]} if len(tasks) == 1 else {})}


def current_work():
    return _work.get()


def current_owner():
    return _owner.get()


def current_reservation():
    return _reservation.get()


@contextmanager
def executing(identifier, owner=None):
    token = _work.set(identifier)
    owner_token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(owner_token)
        _work.reset(token)


def for_capacity(capacity):
    from .domain import selected_backend
    cluster = getattr(capacity, "cluster_execution", None)
    if cluster is None or selected_backend() != "postgresql":
        return None
    store = getattr(getattr(cluster, "executor", None), "store", None)
    return BusinessQueue(store) if callable(getattr(type(store), "unit_of_work", None)) else None


@contextmanager
def public_submission():
    # An in-process ASGI transport may copy ContextVars. Public callers never
    # acquire a controller's parent or input reservation from the transport.
    token = _reservation.set(None)
    try:
        with executing(None):
            yield
    finally:
        _reservation.reset(token)


@contextmanager
def admission_errors():
    """Preserve admission statuses for raw domain SQL and ledger transactions."""
    from fastapi import HTTPException
    from psycopg import Error
    from local_platform.execution_errors import AdmissionPaused, QueueFull, UploadTooLarge

    try:
        yield
    except (AdmissionPaused, QueueFull, UploadTooLarge) as exc:
        raise HTTPException(exc.http_status, str(exc)) from exc
    except Error as exc:
        status = {"P0429": 429, "P0503": 503, "P0409": 409, "P0413": 413}.get(exc.sqlstate)
        if status is None:
            raise
        raise HTTPException(status, exc.diag.message_primary) from exc


class BusinessQueue:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def own_lane(self, lane):
        with self.store.unit_of_work():
            term = getattr(self.db, "controller_term", None)
            if term is not None:
                return term.holder
            acquired = self.db.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 7134))", (lane,)
            ).fetchone()[0]
            if not acquired:
                raise AttemptConflict("A controller already owns this business dispatch lane")
        return str(uuid4())

    def release_lane(self, lane):
        if getattr(self.db, "controller_term", None) is not None:
            return
        with self.store.unit_of_work(read_only=True):
            self.db.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 7134))", (lane,))

    def latest(self, lane, source):
        with self.store.unit_of_work(read_only=True):
            return self.db.execute(
                "SELECT * FROM business_work WHERE lane=%s AND source_id=%s ORDER BY round DESC LIMIT 1",
                (lane, source),
            ).fetchone()

    def claim(self, lane, owner, *, source=None):
        with self.store.unit_of_work():
            item = self.db.execute(
                """SELECT * FROM business_work WHERE lane=%s AND (%s::text IS NULL OR source_id=%s)
                AND (state='QUEUED' AND queue_deadline_at>clock_timestamp() AND storage_admission_open()
                    OR state IN ('DISPATCHED','ACTIVE') AND claimed_by IS DISTINCT FROM %s)
                ORDER BY enqueued_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",
                (lane, source, source, owner),
            ).fetchone()
            if item is None:
                return None
            if item["claimed_by"] is not None and item["claimed_by"] != owner:
                # The new lane owner holds the exclusive session lock. Revoke uncommitted staging
                # tickets of its predecessor. Accepted children already own a separate durable task.
                slots = self.db.execute(
                    "SELECT * FROM input_reservations WHERE parent_work_id=%s FOR UPDATE", (item["id"],)
                ).fetchall()
                for slot in slots:
                    if slot["uses_parent_slot"]:
                        self.db.execute("DELETE FROM input_reservations WHERE id=%s", (slot["id"],))
                        self.db.execute("UPDATE business_work SET charged=true WHERE id=%s", (item["id"],))
                        item["charged"] = True
                    else:
                        self.db.execute("SELECT release_input_reservation(%s)", (slot["id"],))
            # A batch coordinator owns no Pod itself. Its individual members go through admission.
            release = lane == "batch" and item["charged"]
            if release:
                self.db.execute("SELECT business_slots(%s,-1)", (item["project_id"],))
            return self.db.execute(
                """UPDATE business_work SET state=CASE WHEN state='QUEUED' THEN 'DISPATCHED' ELSE state END,
                charged=charged AND NOT %s, claimed_by=%s, claimed_at=coalesce(claimed_at,clock_timestamp())
                WHERE id=%s RETURNING *""",
                (release, owner, item["id"]),
            ).fetchone()

    def restart_state(self, lane, source):
        row = self.latest(lane, source)
        if row and row["state"] in {"QUEUED", "DISPATCHED", "ACTIVE", "CANCELLING", "RECOVERY_REQUIRED"}:
            return row["state"]
        return None

    def retry_claim(self, lane, work_id, owner):
        """Make this owner's still-open work eligible for the ordinary claim order."""
        with self.store.unit_of_work():
            self.db.execute(
                "UPDATE business_work SET claimed_by=NULL WHERE id=%s AND lane=%s AND claimed_by=%s "
                "AND state IN ('DISPATCHED','ACTIVE')", (work_id, lane, owner))

    def work_round(self):
        parent = current_work()
        if parent is None:
            return 1
        with self.store.unit_of_work(read_only=True):
            row = self.db.execute("SELECT round FROM business_work WHERE id=%s AND claimed_by=%s",
                                  (parent, current_owner())).fetchone()
            if not row:
                raise AttemptFenced("Business dispatch is no longer owned")
            return row[0]

    def child(self, scope, source):
        parent = current_work()
        if parent is None:
            return None
        with self.store.unit_of_work(read_only=True):
            return self.db.execute(
                """SELECT * FROM tasks WHERE parent_work_id=%s AND scope=%s AND source_id=%s""",
                (parent, scope, source),
            ).fetchone()

    def _reserve(self, lane, source, queue_wait_seconds=None):
        parent = current_work()
        with admission_errors(), self.store.unit_of_work():
            if parent is None and (lane == "domain:generation" or lane.startswith("task:")):
                return self.db.execute("SELECT stage_public_input(%s,%s)", (lane, source)).fetchone()[0]
            if parent:
                item = self.db.execute("SELECT * FROM business_work WHERE id=%s FOR UPDATE", (parent,)).fetchone()
                if item is None or item["state"] not in {"DISPATCHED", "ACTIVE"} or item["claimed_by"] != current_owner():
                    raise AttemptFenced("Business work is no longer authorized to dispatch")
            else:
                item = None
            if item and item["charged"]:
                deadline = item["queue_deadline_at"]
                if self.db.execute("SELECT clock_timestamp()>=%s::timestamptz", (deadline,)).fetchone()[0]:
                    raise AttemptConflict("QUEUE_DEADLINE")
                self.db.execute("UPDATE business_work SET charged=false WHERE id=%s", (parent,))
            else:
                deadline = self.db.execute(
                    "SELECT clock_timestamp()+make_interval(secs=>business_slots('default',1))"
                ).fetchone()[0]
            if queue_wait_seconds is not None:
                deadline = self.db.execute(
                    "SELECT least(%s::timestamptz, coalesce(%s::timestamptz,clock_timestamp())+make_interval(secs=>%s))",
                    (deadline, item["enqueued_at"] if item and item["charged"] else None, queue_wait_seconds),
                ).fetchone()[0]
            reservation = self.db.execute(
                """INSERT INTO input_reservations(project_id,lane,source_id,parent_work_id,deadline_at,uses_parent_slot)
                VALUES('default',%s,%s,%s,%s,%s) ON CONFLICT(project_id,lane,source_id) DO NOTHING RETURNING id""",
                (lane, source, parent, deadline, bool(item and item["charged"])),
            ).fetchone()
            if reservation is None:
                raise AttemptConflict("INPUT_STAGING_IN_PROGRESS")
            return reservation[0]

    @contextmanager
    def reserve(self, lane, source, *, queue_wait_seconds=None):
        reservation = self._reserve(lane, source, queue_wait_seconds)
        token = _reservation.set(reservation)
        try:
            yield
        finally:
            _reservation.reset(token)
            with self.store.unit_of_work():
                if current_work() is None and (lane == "domain:generation" or lane.startswith("task:")):
                    self.db.execute("SELECT release_public_input(%s)", (reservation,))
                else:
                    self.db.execute("SELECT release_input_reservation(%s)", (reservation,))

    def read(self, lane, source):
        with self.store.unit_of_work(read_only=True):
            rows = self.db.execute(
                """SELECT id,parent_work_id,project_id,lane,source_id,round,state,enqueued_at,queue_deadline_at,
                claimed_at,reason,revision,updated_at FROM business_work
                WHERE project_id='default' AND lane=%s AND source_id=%s ORDER BY round""", (lane, source)
            ).fetchall()
            if not rows:
                raise KeyError("Business work does not exist")
            for row in rows:
                row["tasks"] = self.db.execute(
                    """SELECT id AS task_id,status,scope,source_id,current_attempt_id FROM tasks
                    WHERE parent_work_id=%s ORDER BY created_at,id""", (row["id"],)
                ).fetchall()
            return {"lane": lane, "source_id": source, "rounds": rows}

    def maintain(self, *, reconcile_counts=False):
        """Expire bounded sets in short transactions; due rows remain visible after a crash."""
        with self.store.unit_of_work(read_only=True):
            expired = self.db.execute(
                """SELECT id FROM business_work w WHERE state IN ('QUEUED','DISPATCHED','ACTIVE')
                AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS (
                    SELECT 1 FROM input_reservations WHERE parent_work_id=w.id AND uses_parent_slot))
                ORDER BY queue_deadline_at,id LIMIT 64"""
            ).fetchall()
            staged = self.db.execute(
                """SELECT id FROM input_reservations WHERE deadline_at<=clock_timestamp()
                ORDER BY deadline_at,id LIMIT 64"""
            ).fetchall()
        for row in expired:
            with self.store.unit_of_work():
                self.db.execute("SELECT expire_business_source(%s)", (row[0],))
        for row in staged:
            with self.store.unit_of_work():
                self.db.execute("SELECT release_input_reservation(%s)", (row[0],))
        with self.store.unit_of_work():
            self.db.execute(
                """UPDATE business_work w SET state='CANCELLED' WHERE w.state='CANCELLING' AND w.source_cancelled
                AND NOT EXISTS (SELECT 1 FROM tasks t JOIN task_attempts a ON a.task_id=t.id
                    WHERE t.parent_work_id=w.id AND NOT a.reclaimed)"""
            )
        if reconcile_counts:
            with self.store.unit_of_work():
                # Admission and counter repair lock global before project. Read the authoritative
                # rows only after acquiring these locks and under READ COMMITTED.
                self.db.execute("SELECT 1 FROM queue_limits ORDER BY category,name FOR UPDATE").fetchall()
                self.db.execute(
                    """WITH waiting AS (
                        SELECT project_id FROM tasks WHERE status='QUEUED'
                        UNION ALL SELECT project_id FROM business_work WHERE charged
                        UNION ALL SELECT project_id FROM input_reservations
                    ), totals AS (
                        SELECT 'global' AS category,'global' AS name,count(*) AS n FROM waiting
                        UNION ALL SELECT 'project',project_id,count(*) FROM waiting GROUP BY project_id
                    ), corrected AS (
                        SELECT q.category,q.name,coalesce(t.n,0) AS n
                        FROM queue_limits q LEFT JOIN totals t USING(category,name)
                    ) UPDATE queue_limits q SET queued=c.n FROM corrected c
                    WHERE (q.category,q.name)=(c.category,c.name) AND q.queued<>c.n"""
                )
