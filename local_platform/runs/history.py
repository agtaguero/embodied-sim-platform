"""Paginated run history with one entry per frozen benchmark check."""

import json


def batch_summary_ctes(*, by_id=False):
    # The frozen member list also covers older runs without a batch_id.
    return f"""
        batches AS (
            SELECT id, created_at, payload FROM benchmark_batches {"WHERE id=?" if by_id else ""}
        ),
        members AS (
            SELECT b.id AS batch_id, member.value AS run_id
            FROM batches b CROSS JOIN json_each(b.payload, '$.run_ids') AS member
        ),
        counts AS (
            SELECT m.batch_id,
                   COUNT(CASE WHEN r.status='succeeded' THEN 1 END) AS completed_tasks,
                   COUNT(CASE WHEN r.status='failed' THEN 1 END) AS failed_tasks,
                   COUNT(CASE WHEN r.status='cancelled' THEN 1 END) AS cancelled_tasks,
                   COUNT(CASE WHEN r.status='running' THEN 1 END) AS running_tasks,
                   COUNT(CASE WHEN r.status='queued' THEN 1 END) AS queued_tasks
            FROM members m JOIN runs r ON r.id=m.run_id GROUP BY m.batch_id
        ),
        progress AS (
            SELECT b.id, b.created_at, json_extract(b.payload, '$.benchmark_id') AS benchmark_id,
                   json_extract(b.payload, '$.suite') AS suite,
                   CAST(json_extract(b.payload, '$.planned_tasks') AS INTEGER) AS planned_tasks,
                   COALESCE(CAST(json_extract(b.payload, '$.deleted_tasks') AS INTEGER),0) AS deleted_tasks,
                   COALESCE(c.completed_tasks,0) AS completed_tasks, COALESCE(c.failed_tasks,0) AS failed_tasks,
                   COALESCE(c.cancelled_tasks,0) AS cancelled_tasks, COALESCE(c.running_tasks,0) AS running_tasks,
                   COALESCE(c.queued_tasks,0) AS queued_tasks
            FROM batches b LEFT JOIN counts c ON c.batch_id=b.id
        ),
        summaries AS (
            SELECT progress.*, completed_tasks+failed_tasks+cancelled_tasks+deleted_tasks AS finished_tasks,
                   CASE WHEN running_tasks+queued_tasks=0 THEN
                          CASE WHEN deleted_tasks>0 THEN 'failed' WHEN cancelled_tasks>0 THEN 'cancelled'
                               WHEN failed_tasks>0 THEN 'failed' ELSE 'succeeded' END
                        WHEN running_tasks+completed_tasks+failed_tasks>0 THEN 'running'
                        ELSE 'queued' END AS status
            FROM progress
        )"""


def grouped_history_page(store, page, page_size, status, query):
    query = query.strip()
    batch_filter = ""
    run_filter = "WHERE m.run_id IS NULL"
    args = []
    if query:
        # Searching a member's task name or run ID exposes that individual run and its parent.
        batch_filter = "WHERE instr(lower(id || ' ' || benchmark_id || ' ' || coalesce(suite,'')), lower(?))>0"
        run_filter = """WHERE instr(lower(r.id || ' ' ||
            CASE WHEN m.run_id IS NULL THEN coalesce(json_extract(r.payload,'$.benchmark_id'),'') || ' ' ELSE '' END ||
            coalesce(json_extract(r.payload,'$.task_id'),'')), lower(?))>0"""
        args.extend([query, query])
    status_filter = ""
    if status != "all":
        status_filter = "WHERE status=?"
        args.append(status)
    ctes = f"""WITH {batch_summary_ctes()}, entries AS (
        SELECT 'batch' AS kind, id, created_at, status, NULL AS parent_id FROM summaries {batch_filter}
        UNION ALL
        SELECT 'run', r.id, r.created_at, r.status, m.batch_id
        FROM runs r LEFT JOIN members m ON m.run_id=r.id {run_filter}
    ), matching AS (SELECT * FROM entries {status_filter})"""

    with store.read_transaction():
        total = store.db.execute(ctes + " SELECT COUNT(*) FROM matching", args).fetchone()[0]
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        rows = store.db.execute(ctes + """, selected AS (
                SELECT * FROM matching ORDER BY created_at DESC, id DESC, kind LIMIT ? OFFSET ?
            )
            SELECT p.kind, p.id, p.parent_id, p.created_at, p.status, r.payload, s.benchmark_id, s.suite,
                   s.planned_tasks, s.finished_tasks, s.failed_tasks, s.deleted_tasks
            FROM selected p
            LEFT JOIN runs r ON p.kind='run' AND r.id=p.id
            LEFT JOIN summaries s ON p.kind='batch' AND s.id=p.id
            ORDER BY p.created_at DESC, p.id DESC, p.kind""", [*args, page_size, (page - 1) * page_size]).fetchall()
        runs = iter(store.public_runs(json.loads(row["payload"]) for row in rows if row["kind"] == "run"))
        items = []
        for row in rows:
            if row["kind"] == "batch":
                summary = {key: row[key] for key in (
                    "id", "created_at", "status", "benchmark_id", "suite", "planned_tasks",
                    "finished_tasks", "failed_tasks", "deleted_tasks")}
                items.append({"record_kind": "batch", **summary})
            else:
                run = next(runs)
                if row["parent_id"]:
                    run["check_batch_id"] = row["parent_id"]
                items.append(run)
    return {"items": items, "total": total, "page": page, "page_size": page_size, "total_pages": total_pages}
