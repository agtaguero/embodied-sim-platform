"""Durable preparation of fixed-instance plans on their qualified target image."""

from contextlib import contextmanager
from queue import Queue
from threading import Event
from uuid import uuid4

from fastapi import HTTPException

from local_platform.execution_errors import AttemptFenced
from local_platform.native.serde import digest
from local_platform.persistence.business_queue import admission_errors, notify_submission, with_dispatch_receipt
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.persistence.postgres import connect
from local_platform.worker_resources import DispatchPool
from .cluster import current_target


class PlanChecks:
    lane = "resource-plan"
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
            "kind": "resource_plan_check",
            "status": self.status[row["phase"]],
            "plan_id": row["plan_id"],
            "error": row["error"],
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }

    def get(self, identifier):
        with self.store.unit_of_work(read_only=True):
            row = self.store.db.execute(
                f"SELECT {self.columns} FROM resource_plan_checks WHERE id=%s", (identifier,)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "固定实例计划校验不存在")
        return with_dispatch_receipt(self._public(row), self.capacity, self.lane)

    def recent(self, version_id):
        with self.store.unit_of_work(read_only=True):
            rows = self.store.db.execute(
                f"""SELECT {self.columns} FROM resource_plan_checks
                WHERE request->'instances' @> jsonb_build_array(jsonb_build_object('version_id',%s::text))
                ORDER BY created_at DESC,id DESC LIMIT 10""",
                (version_id,),
            ).fetchall()
        return [self._public(row) for row in rows]

    def check_key(self, key, request_sha):
        with self.store.unit_of_work(read_only=True):
            pending = self.store.db.execute(
                "SELECT request_sha FROM resource_plan_checks WHERE request_key=%s", (key,)
            ).fetchone()
        if pending and pending["request_sha"] != request_sha:
            raise HTTPException(409, "同一幂等键不能冻结不同计划")
        return pending

    def submit(self, request, key):
        from psycopg.types.json import Jsonb
        from .service import SOURCE

        self.service._key(key)
        key = key or uuid4().hex
        identifier = "plan-check-" + digest(key)
        request_sha = digest(request)
        existing = self.check_key(key, request_sha)
        if not existing:
            with self.store.unit_of_work(read_only=True):
                frozen = self.store.db.execute(
                    "SELECT id,request_sha256 FROM sim_runs.evaluation_plans WHERE idempotency_key=%s", (key,)
                ).fetchone()
            if frozen:
                if frozen["request_sha256"] != digest({"source_kind": SOURCE, "request": request}):
                    raise HTTPException(409, "同一幂等键不能冻结不同计划")
                return self.service.get_plan(frozen["id"])
            try:
                target = current_target(self.service, request["model_id"])
            except (OSError, KeyError, RuntimeError, ValueError) as exc:
                raise HTTPException(409, "固定实例模型资格不可用：" + str(exc)[-650:]) from exc
            with admission_errors(), self.store.unit_of_work():
                self.store.db.execute(
                    """INSERT INTO resource_plan_checks(id,request_key,request_sha,request,target_sha)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                    (identifier, key, request_sha, Jsonb(request), target),
                )
                existing = self.store.db.execute(
                    "SELECT request_sha FROM resource_plan_checks WHERE id=%s", (identifier,)
                ).fetchone()
        if existing["request_sha"] != request_sha:
            raise HTTPException(409, "同一幂等键不能冻结不同计划")
        notify_submission(self.wake, identifier, self.capacity)
        return self.get(identifier)

    @staticmethod
    def complete(domain_db, identifier, plan_id):
        row = domain_db.execute(
            """UPDATE sim_platform.resource_plan_checks SET phase='SUCCEEDED',plan_id=?,
            finished_at=clock_timestamp() WHERE id=? AND phase='ACTIVE' RETURNING id""",
            (plan_id, identifier),
        ).fetchone()
        if not row:
            raise AttemptFenced("固定实例校验已过期或已被另一控制器完成")

    def execute(self, identifier):
        with self.store.unit_of_work():
            row = self.store.db.execute(
                """UPDATE resource_plan_checks SET phase='ACTIVE'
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
            reason = str(error.detail if isinstance(error, HTTPException) else error)[-1000:]
            with self.store.unit_of_work():
                self.store.db.execute(
                    """UPDATE resource_plan_checks
                    SET phase='FAILED',error=%s,finished_at=clock_timestamp() WHERE id=%s AND phase='ACTIVE'""",
                    (reason, identifier),
                )
