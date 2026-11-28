"""Persistent all-or-nothing suite submission, using the existing run queue."""

import hashlib
import json
import uuid
from fastapi import Header, HTTPException
from local_platform.persistence.business_queue import notify_submission
from local_platform.persistence.domain import local_statement


def install_routes(app, manager):
    from .models import BatchCreate, RunCreate
    from .codec import encode, now
    store = manager.store
    with store.lock, store.db:
        local_statement(store.db, """CREATE TABLE IF NOT EXISTS benchmark_batches (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL,
            idempotency_key TEXT UNIQUE, request_sha256 TEXT NOT NULL
        )""")

    def snapshot(batch_id):
        with store.lock:
            row = store.db.execute("SELECT payload FROM benchmark_batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "套件运行不存在")
            batch = json.loads(row[0])
            # Keep large trajectories and private bindings inside the database.
            projection = """json_remove(r.payload, '$.result', '$.execution_binding',
                           '$._runtime_config', '$._command_prefix', '$._expected_versions', '$._policy_epoch')"""
            if getattr(store.db, "dialect", None) == "postgresql":
                projection = """run_json_text(run_projection(r.payload) - ARRAY['result','execution_binding','_runtime_config',
                                '_command_prefix','_expected_versions','_policy_epoch'])"""
            rows = store.db.execute(f"""
                SELECT {projection} AS public_payload,
                       CASE WHEN r.status = 'succeeded'
                            THEN json_extract(r.payload, '$.result.episodes') END AS episodes
                FROM json_each(?) AS selected
                JOIN runs AS r ON r.id = selected.value
                ORDER BY CAST(selected.key AS INTEGER)
            """, (json.dumps(batch["run_ids"]),)).fetchall()
            if len(rows) != len(batch["run_ids"]):
                raise HTTPException(404, "运行不存在")
        # Keep the generic filter as well: newly added private fields must never
        # become public just because the SQL projection predates them.
        runs = [store.public(json.loads(row["public_payload"])) for row in rows]
        counts = {status: sum(run["status"] == status for run in runs)
                  for status in ("queued", "running", "succeeded", "failed", "cancelled")}
        deleted = batch.get("deleted_tasks", 0)
        complete = counts["succeeded"] + counts["failed"] + counts["cancelled"] == len(runs)
        status = ("failed" if deleted else "cancelled" if counts["cancelled"] else "failed" if counts["failed"] else "succeeded") if complete else (
            "running" if counts["running"] or counts["succeeded"] or counts["failed"] else "queued")
        coverage = counts["succeeded"] / batch["planned_tasks"]
        episodes = ([episode for row in rows for episode in json.loads(row["episodes"] or "[]")]
                    if coverage == 1 else [])
        score = (sum(episode["success"] for episode in episodes) / len(episodes)
                 if coverage == 1 and episodes and all(isinstance(episode.get("success"), bool) for episode in episodes) else None)
        return dict(batch, status=status, completed_tasks=counts["succeeded"], failed_tasks=counts["failed"],
                    cancelled_tasks=counts["cancelled"], running_tasks=counts["running"], queued_tasks=counts["queued"],
                    finished_tasks=sum(counts[k] for k in ("succeeded", "failed", "cancelled")) + deleted,
                    deleted_tasks=deleted, results_complete=not deleted,
                    coverage=coverage, environment_success_rate=score, eligible_for_comparison=False,
                    validation_kind="environment_smoke_test", runs=runs)

    @app.get("/api/batches")
    def batches():
        with store.lock:
            ids = [row[0] for row in store.db.execute("SELECT id FROM benchmark_batches ORDER BY created_at DESC LIMIT 50").fetchall()]
        return {"items": [snapshot(identifier) for identifier in ids]}

    @app.get("/api/batches/{batch_id}")
    def batch(batch_id: str):
        return snapshot(batch_id)

    @app.post("/api/batches", status_code=202)
    def create_batch(spec: BatchCreate, idempotency_key: str | None = Header(default=None)):
        if idempotency_key is not None and not 1 <= len(idempotency_key) <= 128:
            raise HTTPException(422, "幂等键长度应为 1–128")
        with store.submission_lock("batch", idempotency_key) as check:
            return submit_batch(spec, idempotency_key, check)

    def submit_batch(spec, idempotency_key, check):
        request_sha = hashlib.sha256(json.dumps(spec.model_dump(), sort_keys=True).encode()).hexdigest()
        if idempotency_key:
            with store.lock:
                previous = store.db.execute("SELECT id,request_sha256 FROM benchmark_batches WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if previous:
                if previous["request_sha256"] != request_sha:
                    raise HTTPException(409, "同一幂等键不能提交不同套件")
                return snapshot(previous["id"])
        catalog = manager.inspect()[0]
        benchmark = next((item for item in catalog if item["id"] == spec.benchmark_id), None)
        if benchmark is None:
            raise HTTPException(422, "未知机器人 benchmark")
        tasks = [task for task in benchmark["tasks"] if spec.suite is None or task.get("suite", "default") == spec.suite]
        if spec.task_ids is not None:
            if len(set(spec.task_ids)) != len(spec.task_ids):
                raise HTTPException(422, "任务清单不能重复")
            selected = set(spec.task_ids)
            if selected - {task["id"] for task in tasks}:
                raise HTTPException(422, "任务不属于所选 benchmark / 套件")
            tasks = [task for task in tasks if task["id"] in selected]
        if not tasks:
            raise HTTPException(422, "套件不包含任务")
        blocked = [task for task in tasks if task.get("available") is False]
        if blocked:
            raise HTTPException(409, f"选定任务中 {len(blocked)} 项未就绪，整套未提交：" + "；".join(f"{task['id']}: {task.get('reason', '缺少运行条件')}" for task in blocked[:5]))
        base = spec.model_dump(exclude={"suite", "task_ids", "max_steps"})
        prepared = []
        for task in tasks:
            run_spec = RunCreate(**base, task_id=task["id"], backend_id=benchmark["backends"][0]["id"],
                                 max_steps=spec.max_steps or task.get("max_episode_steps") or 200)
            prepared.append((run_spec.model_dump(), manager.prepare(run_spec)))
        identifier, timestamp = uuid.uuid4().hex[:16], now()
        config = manager.config()
        new_runs = [store.new_run(run_spec, config, binding, created_at=timestamp, batch_id=identifier,
                                  submission_origin="batch")
                    for run_spec, binding in prepared]
        value = dict(id=identifier, created_at=timestamp, benchmark_id=spec.benchmark_id, suite=spec.suite,
                     planned_tasks=len(new_runs), planned_episodes=len(new_runs) * spec.episodes,
                     run_ids=[run["id"] for run in new_runs], request=spec.model_dump())
        # Validate serialization before beginning the transaction. No child can be
        # observed or executed unless the entire frozen batch is committed.
        payloads = [encode(run) for run in new_runs]
        with store.write_transaction():
            if check:
                check()
            if idempotency_key:
                previous = store.db.execute("SELECT id,request_sha256 FROM benchmark_batches WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if previous:
                    if previous["request_sha256"] != request_sha:
                        raise HTTPException(409, "同一幂等键不能提交不同套件")
                    return snapshot(previous["id"])
            for run, payload in zip(new_runs, payloads):
                store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], "queued", timestamp, payload))
            store.db.execute("INSERT INTO benchmark_batches VALUES(?,?,?,?,?)", (identifier, timestamp, encode(value), idempotency_key, request_sha))
        for run in new_runs:
            store.log(run["id"], f"套件 {identifier} 已冻结全部 {len(new_runs)} 个任务；此运行是环境检查。")
            notify_submission(manager.queue, run["id"], getattr(manager, "compute_lock", None))
        return snapshot(identifier)

    @app.post("/api/batches/{batch_id}/cancel")
    def cancel_batch(batch_id: str):
        value = snapshot(batch_id)
        for run_id in value["run_ids"]:
            try:
                manager.cancel(run_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
        return snapshot(batch_id)
