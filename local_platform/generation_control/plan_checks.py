"""Prepare a generation plan using its declared worker and the project queue."""
from contextlib import nullcontext
from dataclasses import asdict
from uuid import uuid4

from fastapi import HTTPException

from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.execution_errors import AttemptFenced
from local_platform.native.content import digest
from local_platform.plan_check_queue import PlanCheckQueue


class GenerationPlanChecks(PlanCheckQueue):
    lane = "generation-plan"
    table = "generation_plan_checks"
    kind = "generation_plan_check"
    missing = "生成计划校验不存在"
    columns = PlanCheckQueue.columns + ",error_status"

    def _public(self, row):
        return {**super()._public(row), "error_status": row["error_status"]}

    def wait_for_plan(self, identifier):
        while not self.service.stop.is_set():
            state = self.get(identifier)
            if state["status"] == "succeeded":
                return self.service.plan(state["plan_id"])
            if state["status"] in {"failed", "expired"}:
                raise HTTPException(state["error_status"] or 409, state["error"])
            self.service.stop.wait(.25)
        raise HTTPException(503, "生成计划服务正在停止")

    def fail(self, identifier, error):
        status = error.status_code if isinstance(error, HTTPException) else 500
        reason = str(error.detail if isinstance(error, HTTPException) else error)[-1000:]
        with self.store.unit_of_work():
            self.store.db.execute(
                """UPDATE generation_plan_checks SET phase='FAILED',error=%s,error_status=%s,
                finished_at=clock_timestamp() WHERE id=%s AND phase='ACTIVE'""",
                (reason, status, identifier),
            )

    @staticmethod
    def identifier(key):
        return "gcheck-" + digest(key)

    def target(self, recipe_id):
        from local_platform.generation.catalog import recipe_definitions

        declared = next((row for row, _ in recipe_definitions() if row["id"] == recipe_id), None)
        if declared is None:
            raise HTTPException(404, "生成配方不存在")
        cluster = self.service.manager.cluster_execution
        config = cluster.executor.configuration
        route = "generation." + declared["provider"]
        profile = cluster.profile_for("cli.generation", route=route)
        if cluster.profile_for("generation.freeze", route=route).sha256 != profile.sha256:
            raise HTTPException(409, "生成校验和执行需要同一目标镜像与资源配置")
        target = digest([recipe_id, route, profile.sha256, config.runtime_root, config.input_root,
                         config.output_root, config.namespace, [asdict(volume) for volume in config.volumes]])
        return route, profile, target

    def submit(self, request, key):
        if request["max_candidates"] < request["target_episodes"]:
            raise HTTPException(422, "候选预算不能少于目标回合数")
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        key = key or uuid4().hex
        identifier = self.identifier(key)
        request_sha = digest(request)
        if self.check_key(key, request_sha):
            return self.receipt(identifier)
        previous = self.service._idempotent("plan", key, request)
        if previous and previous.get("id"):
            return self.service.plan(previous["id"])
        _, _, target = self.target(request["recipe_id"])
        return self.enqueue(identifier, key, request_sha, request, target)

    def recent(self, recipe_id):
        with self.store.unit_of_work(read_only=True):
            rows = self.store.db.execute(
                f"""SELECT {self.columns} FROM generation_plan_checks WHERE request->>'recipe_id'=%s
                ORDER BY created_at DESC,id DESC LIMIT 10""", (recipe_id,)
            ).fetchall()
        return [self._public(row) for row in rows]

    def complete(self, identifier, plan_id):
        row = self.service.records.database.db.execute(
            """UPDATE generation_plan_checks SET phase='SUCCEEDED',plan_id=%s,finished_at=clock_timestamp()
            WHERE id=%s AND phase='ACTIVE' RETURNING id""", (plan_id, identifier)
        ).fetchone()
        if row is None:
            raise AttemptFenced("生成计划校验已过期或已由另一控制器完成")

    def freeze(self, recipe_id, check_id, expected_target):
        route, profile, target = self.target(recipe_id)
        if target != expected_target:
            raise HTTPException(409, "生成校验排队期间目标镜像、资源配置或输入绑定已改变")
        cluster = self.service.manager.cluster_execution
        runner = RemoteWorkerRunner(cluster)
        fixed = runner.configuration.immutable_input_identity(profile)
        invocation = {"recipe_id": recipe_id}
        with self.cache_lock(target) if fixed else nullcontext() as db:
            saved = None
            if db is not None:
                saved = db.execute(
                    """SELECT c.attempt_id,c.result_sha FROM generation_preflight_cache c
                    JOIN tasks t ON t.current_attempt_id=c.attempt_id
                    WHERE c.identity_sha=%s AND t.project_id='default' AND t.scope='generation_freeze'
                    AND t.status='SUCCEEDED' AND t.desired_state='RUN' AND EXISTS(
                       SELECT 1 FROM publications p WHERE p.task_id=t.id AND p.attempt_id=c.attempt_id
                       AND p.result_slot='execution-output')""", (target,)
                ).fetchone()
            if saved:
                attempt = self.store.get(saved[0])
                if (attempt["result_sha256"] != saved[1] or attempt["envelope"]["profile_sha256"] != profile.sha256
                        or attempt["envelope"]["handler"] != "generation.freeze"
                        or attempt["envelope"]["payload"]["invocation"] != invocation):
                    raise AttemptFenced("封存的生成校验证据与当前请求不一致")
                checked = runner.verify(RemoteHandle(runner, attempt), attempt)
            else:
                checked = runner.run("generation_freeze", check_id, "generation.freeze", invocation,
                                     route=route, cancelled=self.service.stop.is_set)
            with checked:
                recipe = self.service.bound_recipe(recipe_id, route, profile, checked)
                if db is not None and saved is None and recipe.get("dependencies_ready") is True:
                    db.execute(
                        """INSERT INTO generation_preflight_cache(identity_sha,attempt_id,result_sha)
                        VALUES(%s,%s,%s) ON CONFLICT(identity_sha) DO UPDATE SET
                        attempt_id=excluded.attempt_id,result_sha=excluded.result_sha""",
                        (target, checked.attempt["attempt_id"], checked.attempt["result_sha256"])
                    )
                return recipe
