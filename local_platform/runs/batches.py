"""Persistent all-or-nothing suite submission, using the existing run queue."""

import hashlib
import json
import uuid
from fastapi import Header, HTTPException
from local_platform.persistence.business_queue import notify_submission
from .history import batch_summary_ctes


def batch_snapshot(store, batch_id):
    with store.read_transaction():
        summary = store.db.execute(f"""WITH {batch_summary_ctes(by_id=True)}
            SELECT batches.payload, summaries.* FROM batches JOIN summaries ON summaries.id=batches.id""",
            (batch_id,)).fetchone()
        if summary is None:
            raise HTTPException(404, "套件运行不存在")
        batch = json.loads(summary["payload"])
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
        runs = store.public_runs(json.loads(row["public_payload"]) for row in rows)
    counts = {key: summary[key] for key in ("status", "completed_tasks", "failed_tasks", "cancelled_tasks",
                                       "running_tasks", "queued_tasks", "finished_tasks", "deleted_tasks")}
    coverage = counts["completed_tasks"] / batch["planned_tasks"]
    episodes = ([episode for row in rows for episode in json.loads(row["episodes"] or "[]")]
                if coverage == 1 else [])
    score = (sum(episode["success"] for episode in episodes) / len(episodes)
             if coverage == 1 and episodes and all(isinstance(episode.get("success"), bool) for episode in episodes) else None)
    return dict(batch, **counts, results_complete=not counts["deleted_tasks"],
                coverage=coverage, environment_success_rate=score, eligible_for_comparison=False,
                validation_kind="environment_smoke_test", runs=runs)


def mount_batch_query(app, store):
    @app.get("/api/batches/{batch_id}")
    def batch(batch_id: str):
        return batch_snapshot(store(), batch_id)


def install_routes(app, manager):
    from .models import BatchCreate, RunCreate
    from .codec import encode, now
    store = manager.store
    mount_batch_query(app, lambda: store)

    @app.get("/api/batches")
    def batches():
        with store.lock:
            ids = [row[0] for row in store.db.execute("SELECT id FROM benchmark_batches ORDER BY created_at DESC LIMIT 50").fetchall()]
        return {"items": [batch_snapshot(store, identifier) for identifier in ids]}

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
                return batch_snapshot(store, previous["id"])
        routes = getattr(getattr(manager, "cluster_execution", None), "environment_routes", None)
        if routes:
            # Select from the same static task list as the UI. Each selected task
            # is admitted separately on its actual image before any run is stored.
            from local_platform.benchmarks.catalog import ACTIVE_BENCHMARKS, manifest
            from local_platform.runtimes import DEFINITIONS
            if spec.benchmark_id not in ACTIVE_BENCHMARKS:
                raise HTTPException(422, "未知机器人 benchmark")
            benchmark = manifest(spec.benchmark_id)
            backend_id = DEFINITIONS[spec.benchmark_id][2]
        else:
            catalog = manager.inspect()[0]
            benchmark = next((item for item in catalog if item["id"] == spec.benchmark_id), None)
            if benchmark is None:
                raise HTTPException(422, "未知机器人 benchmark")
            backend_id = benchmark["backends"][0]["id"]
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
        blocked = [task for task in tasks if not routes and task.get("available") is False]
        if blocked:
            raise HTTPException(409, f"选定任务中 {len(blocked)} 项未就绪，整套未提交：" + "；".join(f"{task['id']}: {task.get('reason', '缺少运行条件')}" for task in blocked[:5]))
        base = spec.model_dump(exclude={"suite", "task_ids", "max_steps"})
        prepared = []
        for task in tasks:
            run_spec = RunCreate(**base, task_id=task["id"], backend_id=backend_id,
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
                    return batch_snapshot(store, previous["id"])
            for run, payload in zip(new_runs, payloads):
                store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run["id"], "queued", timestamp, payload))
            store.db.execute("INSERT INTO benchmark_batches VALUES(?,?,?,?,?)", (identifier, timestamp, encode(value), idempotency_key, request_sha))
        for run in new_runs:
            store.log(run["id"], f"套件 {identifier} 已冻结全部 {len(new_runs)} 个任务；此运行是环境检查。")
            notify_submission(manager.queue, run["id"], getattr(manager, "compute_lock", None))
        return batch_snapshot(store, identifier)

    @app.post("/api/batches/{batch_id}/cancel")
    def cancel_batch(batch_id: str):
        value = batch_snapshot(store, batch_id)
        for run_id in value["run_ids"]:
            try:
                manager.cancel(run_id)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
        return batch_snapshot(store, batch_id)
