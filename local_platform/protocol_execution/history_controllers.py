"""Retired controller ledger reads and terminal cleanup; no replay or launch."""
import json

from local_platform.persistence.domain import has_table, local_schema
from local_platform.native.serde import now

TERMINAL = {"succeeded", "failed", "cancelled"}


def initialize(service):
    """Retain task outcomes independently of deletable driver run rows."""
    with service.store.lock, service.store.db:
        local_schema(service.store.db, """
            CREATE TABLE IF NOT EXISTS protocol_task_attempts (
                execution_id TEXT NOT NULL REFERENCES protocol_executions(id),
                group_case_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                run_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, error TEXT,
                run_deleted INTEGER NOT NULL DEFAULT 0 CHECK(run_deleted IN (0,1)),
                PRIMARY KEY(execution_id, group_case_id, ordinal));
            DROP TRIGGER IF EXISTS protocol_task_attempt_update;
            CREATE TRIGGER protocol_task_attempt_update AFTER UPDATE ON runs
            WHEN json_extract(NEW.payload,'$.protocol_task_controller')=1
            BEGIN
                UPDATE protocol_task_attempts SET status=CASE WHEN NEW.status='succeeded' THEN 'running' ELSE NEW.status END,
                    error=json_extract(NEW.payload,'$.error') WHERE run_id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS protocol_task_attempt_delete AFTER DELETE ON runs
            WHEN json_extract(OLD.payload,'$.protocol_task_controller')=1
            BEGIN
                UPDATE protocol_task_attempts SET run_deleted=1 WHERE run_id=OLD.id;
            END;
        """)


def _owned_controllers(service):
    owned = set()
    for name in ("executing", "processes", "policy_processes", "execution_leases", "_pending_execution_cleanup"):
        owned.update(getattr(service.manager, name, {}))
    return owned


def controller_rows(db, execution_id):
    """Read-only projection for report snapshots, including older databases."""
    if not has_table(db,"protocol_task_attempts"):
        return []
    rows = db.execute("""SELECT a.* FROM protocol_task_attempts a
        WHERE execution_id=? AND ordinal=(SELECT MAX(b.ordinal) FROM protocol_task_attempts b
            WHERE b.execution_id=a.execution_id AND b.group_case_id=a.group_case_id)
        ORDER BY group_case_id""", (execution_id,)).fetchall()
    return [dict(row) | {"run_deleted": bool(row["run_deleted"])} for row in rows]


def controller_summary(service, execution_id):
    """Read latest task attempts; failed/deleted drivers still prevent completion."""
    with service.manager.proc_lock, service.store.lock:
        controllers = controller_rows(service.store.db, execution_id)
        all_ids = {row[0] for row in service.store.db.execute(
            "SELECT run_id FROM protocol_task_attempts WHERE execution_id=?", (execution_id,))}
        cleanup = sorted(all_ids & _owned_controllers(service))
    counts = {status: sum(row["status"] == status for row in controllers)
              for status in ("queued", "running", "succeeded", "failed", "cancelled")}
    errors = [{key: row[key] for key in ("group_case_id", "run_id", "status", "error", "run_deleted")}
              for row in controllers if row["status"] in {"failed", "cancelled"}]
    return {"controllers": controllers, "counts": counts, "errors": errors,
            "complete": bool(controllers) and counts["succeeded"] == len(controllers) and not cleanup,
            "active": bool(counts["queued"] or counts["running"] or cleanup), "cleanup_pending": cleanup}


def recover_controllers(service):
    """Startup only, after ownership acquisition and Store recovery.

    A terminal run without its post-cleanup acknowledgement does not prove task
    completion. Preserve case results; the retired evaluator cannot be resumed.
    """
    with service.store.lock, service.store.db:
        service.store.db.execute("""UPDATE protocol_task_attempts SET status='failed',
            error='控制服务重启时任务成功确认尚未完成；旧执行已退役，仅保留案例结果'
            WHERE status IN ('queued','running')""")


def live_controllers(service, execution_id):
    """Include terminal controllers whose process or lease is still being reaped."""
    with service.manager.proc_lock, service.store.lock:
        rows = service.store.db.execute(
            "SELECT payload FROM runs WHERE json_extract(payload,'$.protocol_execution_id')=? "
            "AND CAST(json_extract(payload,'$.protocol_task_controller') AS TEXT)='1'", (execution_id,)).fetchall()
        owned = _owned_controllers(service)
    return [run for row in rows if (run := json.loads(row[0]))["status"] not in TERMINAL or run["id"] in owned]


def finalize_controller_children(service, run_id):
    """Called after driver exit, including failures before policy startup."""
    run = service.store.get(run_id, private=True)
    if run.get("protocol_task_controller") is not True:
        return
    if run["status"] not in TERMINAL:
        run = service.store.update(run_id, status="failed", finished_at=now(),
                                   error="旧任务控制器未正常完成；执行已退役，仅保留历史案例")
    status = "cancelled" if run["status"] == "cancelled" else "failed"
    with service.store.lock:
        rows = service.store.db.execute(
            "SELECT id FROM runs WHERE json_extract(payload,'$.protocol_task_controller_id')=? "
            "AND json_extract(payload,'$.protocol_execution_id')=? AND status NOT IN ('succeeded','failed','cancelled')",
            (run_id, run["protocol_execution_id"])).fetchall()
    for row in rows:
        service.store.update(row[0], status=status, finished_at=now(),
                             error=run.get("error") or "任务控制器已结束，此案例尚未完成")


def cancel_controllers(service, execution_id):
    for run in live_controllers(service, execution_id):
        service.manager.cancel(run["id"])
        finalize_controller_children(service, run["id"])
