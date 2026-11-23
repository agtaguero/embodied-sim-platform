"""Durable preparation of fixed-instance plans on their qualified target image."""

from uuid import uuid4

from fastapi import HTTPException

from local_platform.execution_errors import AttemptFenced
from local_platform.native.serde import digest
from local_platform.plan_check_queue import PlanCheckQueue
from .cluster import current_target


class PlanChecks(PlanCheckQueue):
    lane = "resource-plan"
    table = "resource_plan_checks"
    kind = "resource_plan_check"
    missing = "固定实例计划校验不存在"

    def recent(self, version_id):
        with self.store.unit_of_work(read_only=True):
            rows = self.store.db.execute(
                f"""SELECT {self.columns} FROM resource_plan_checks
                WHERE request->'instances' @> jsonb_build_array(jsonb_build_object('version_id',%s::text))
                ORDER BY created_at DESC,id DESC LIMIT 10""",
                (version_id,),
            ).fetchall()
        return [self._public(row) for row in rows]

    def submit(self, request, key):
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
            return self.enqueue(identifier, key, request_sha, request, target)
        return self.receipt(identifier)

    @staticmethod
    def complete(domain_db, identifier, plan_id):
        row = domain_db.execute(
            """UPDATE sim_platform.resource_plan_checks SET phase='SUCCEEDED',plan_id=?,
            finished_at=clock_timestamp() WHERE id=? AND phase='ACTIVE' RETURNING id""",
            (plan_id, identifier),
        ).fetchone()
        if not row:
            raise AttemptFenced("固定实例校验已过期或已被另一控制器完成")
