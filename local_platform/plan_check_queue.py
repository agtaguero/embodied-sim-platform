"""Dispatch and receipts for persistent native preflight requests."""

from contextlib import contextmanager
from queue import Queue
from threading import Event

from fastapi import HTTPException

from local_platform.persistence.business_queue import admission_errors, notify_submission, with_dispatch_receipt
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.persistence.postgres import connect
from local_platform.worker_resources import DispatchPool


class PlanCheckQueue:
    """Subclasses select a project-owned table and a durable business lane."""
    columns = "id,phase,plan_id,error,created_at,finished_at"
    status = {
        "QUEUED": "queued",
        "ACTIVE": "running",
        "SUCCEEDED": "succeeded",
        "FAILED": "failed",
        "EXPIRED": "expired",
    }

    def __init__(self, service, queue):
        self.service = service
        self.store = queue.store
        self.capacity = service.manager.compute_lock
        self.wake = Queue()
        self.stop = Event()
        self.pool = None

    def start(self):
        self.stop.clear()
        self.pool = DispatchPool(
            self.wake, self.execute, self.capacity, self.stop, self.lane, business_lane=self.lane
        ).start()

    def close(self):
        if self.pool is not None:
            self.pool.close(timeout=75)
            self.pool = None

    @contextmanager
    def cache_lock(self, target):
        # The worker can take minutes. Keep the shared attempt connection and
        # unrelated models free while coalescing this exact immutable target.
        term = getattr(self.store.db, "controller_term", None)
        with connect(self.store.database.credential, controller_term=term) as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,7342))", (target,))
            yield db

    def _public(self, row):
        return {
            "id": row["id"],
            "kind": self.kind,
            "status": self.status[row["phase"]],
            "plan_id": row["plan_id"],
            "error": row["error"],
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }

    def get(self, identifier):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute(
                f"SELECT {self.columns} FROM {self.table} WHERE id=%s", (identifier,)
            ).fetchone()
        if row is None:
            raise HTTPException(404, self.missing)
        return with_dispatch_receipt(self._public(row), self.capacity, self.lane)

    def check_key(self, key, request_sha):
        with self.store.unit_of_work(read_only=True):
            pending = self.store.db.execute(
                f"SELECT request_sha FROM {self.table} WHERE request_key=%s", (key,)
            ).fetchone()
        if pending and pending["request_sha"] != request_sha:
            raise HTTPException(409, "同一幂等键不能冻结不同计划")
        return pending

    def enqueue(self, identifier, key, request_sha, request, target):
        from psycopg.types.json import Jsonb

        with admission_errors(), self.store.unit_of_work():
            self.store.db.execute(
                f"""INSERT INTO {self.table}(id,request_key,request_sha,request,target_sha)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                (identifier, key, request_sha, Jsonb(request), target),
            )
            existing = self.store.db.execute(
                f"SELECT request_sha FROM {self.table} WHERE id=%s", (identifier,)
            ).fetchone()
            if existing["request_sha"] != request_sha:
                raise HTTPException(409, "同一幂等键不能冻结不同计划")
        return self.receipt(identifier)

    def receipt(self, identifier):
        notify_submission(self.wake, identifier, self.capacity)
        return self.get(identifier)

    def execute(self, identifier):
        with self.store.unit_of_work():
            row = self.store.db.execute(
                f"""UPDATE {self.table} SET phase='ACTIVE'
                WHERE id=%s AND phase IN ('QUEUED','ACTIVE') RETURNING request_key,request,target_sha""",
                (identifier,),
            ).fetchone()
        if row is None:
            return
        try:
            self.service.create_plan(
                row["request"], row["request_key"], check_id=identifier, target_sha=row["target_sha"]
            )
        except ControllerTermLost:
            raise
        except (HTTPException, OSError, ValueError, KeyError, RuntimeError) as error:
            self.fail(identifier, error)

    def fail(self, identifier, error):
        reason = str(error.detail if isinstance(error, HTTPException) else error)[-1000:]
        with self.store.unit_of_work():
            self.store.db.execute(
                f"""UPDATE {self.table}
                SET phase='FAILED',error=%s,finished_at=clock_timestamp() WHERE id=%s AND phase='ACTIVE'""",
                (reason, identifier),
            )
