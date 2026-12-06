"""PostgreSQL scheduling policy for qualified remote tasks and their stage deadlines."""

from local_platform.cluster_execution.models import AttemptConflict
from .errors import AdmissionPaused, QueueFull


def execution_source(task):
    # Legacy invocations used the business source ID before project-scoped admission existed.
    return task["source_id"] if task["project_id"] == "default" else "project-task-" + str(task["id"])


class SchedulingRepository:
    def __init__(self, db):
        self.db = db

    def next_task(self):
        # Lock the source before the task, in the same order as worker callbacks and cancellation.
        return self.db.execute("""SELECT t.* FROM tasks t
            JOIN remote_runs r ON (r.scope,r.run_id)=(t.scope,CASE WHEN t.project_id='default' THEN t.source_id
                                                    ELSE 'project-task-' || t.id::text END)
            JOIN queue_limits q ON q.category='project' AND q.name=t.project_id
            JOIN execution_pools p ON p.id=t.pool_id
            WHERE t.status='QUEUED' AND t.desired_state='RUN' AND t.queue_deadline_at>clock_timestamp()
            AND storage_admission_open()
            AND p.active_capacity>=execution_pool_slots(t.spec) +
                (SELECT coalesce(sum(execution_pool_slots(b.spec)),0)
                 FROM task_attempts a JOIN tasks b ON b.id=a.task_id WHERE NOT a.reclaimed AND b.pool_id=p.id)
            ORDER BY q.service_index,
                t.priority+least(32,floor(extract(epoch FROM clock_timestamp()-coalesce(t.enqueued_at,t.created_at))/60)) DESC,
                coalesce(t.enqueued_at,t.created_at), t.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED""").fetchone()

    def reserve_active(self, task):
        pool = self.db.execute(
            "SELECT active_capacity,storage_admission_open() AS storage_ok,execution_pool_slots(%s) AS demand "
            "FROM execution_pools WHERE id=%s FOR UPDATE", (task["spec"], task["pool_id"]),
        ).fetchone()
        if pool is None:
            raise AttemptConflict("Execution pool is not configured")
        if not pool["storage_ok"]:
            raise AdmissionPaused("STORAGE_ADMISSION_PAUSED")
        active = self.db.execute(
            """SELECT coalesce(sum(execution_pool_slots(t.spec)),0)
            FROM task_attempts a JOIN tasks t ON t.id=a.task_id
            WHERE NOT a.reclaimed AND t.pool_id=%s""",
            (task["pool_id"],),
        ).fetchone()[0]
        if active + pool["demand"] > pool["active_capacity"]:
            raise ActivePoolFull("ACTIVE_POOL_FULL")

    def charged(self, task):
        self.db.execute(
            """UPDATE queue_limits SET service_index=service_index+1.0/weight
                           WHERE category='project' AND name=%s""",
            (task["project_id"],),
        )

    def expired(self, limit, grace):
        return self.db.execute(
            """SELECT t.id,t.scope,t.source_id,t.project_id FROM tasks t
            LEFT JOIN worker_leases l ON l.attempt_id=t.current_attempt_id AND l.state='ACTIVE'
            LEFT JOIN result_candidates c ON c.attempt_id=t.current_attempt_id
            LEFT JOIN remote_attempts a ON a.attempt_id=t.current_attempt_id
            LEFT JOIN execution_intents stop ON stop.attempt_id=t.current_attempt_id AND stop.operation='STOP_ATTEMPT'
            WHERE CASE t.status
            WHEN 'CANCELLING' THEN stop.created_at+make_interval(secs=>coalesce((t.spec::jsonb #>> '{profile_snapshot,budgets,termination_seconds}')::int,%s))<=clock_timestamp() AND a.cleanup_complete=0
            WHEN 'QUEUED' THEN t.queue_deadline_at <= clock_timestamp()
            WHEN 'STARTING' THEN t.startup_deadline_at <= clock_timestamp()
            WHEN 'RUNNING' THEN t.run_deadline_at <= clock_timestamp() OR l.expires_at <= clock_timestamp()
            WHEN 'FINALIZING' THEN t.finalize_deadline_at<=clock_timestamp() OR (a.cleanup_complete=0 AND c.exit_deadline_at<=clock_timestamp())
            WHEN 'RECOVERY_REQUIRED' THEN t.stop_reason='FINALIZE_DEADLINE' AND a.cleanup_complete=0 AND c.exit_deadline_at<=clock_timestamp() ELSE false END
            ORDER BY t.updated_at,t.id LIMIT %s""",
            (grace, limit),
        ).fetchall()

    def deadline(self, task_id, grace=60):
        return self.db.execute(
            """SELECT CASE
            WHEN t.status='CANCELLING' AND a.cleanup_complete=0 AND stop.created_at+make_interval(secs=>coalesce((t.spec::jsonb #>> '{profile_snapshot,budgets,termination_seconds}')::int,%s))<=clock_timestamp() THEN 'STOP_UNCONFIRMED'
            WHEN t.status='STARTING' AND t.startup_deadline_at<=clock_timestamp() THEN 'STARTUP_DEADLINE'
            WHEN t.status='RUNNING' AND t.run_deadline_at<=clock_timestamp() THEN 'RUN_DEADLINE'
            WHEN t.status='RUNNING' AND l.state='ACTIVE' AND l.expires_at<=clock_timestamp() THEN 'LEASE_EXPIRED'
            WHEN t.status IN ('FINALIZING','RECOVERY_REQUIRED') AND a.cleanup_complete=0 AND c.exit_deadline_at<=clock_timestamp() THEN 'STOP_AFTER_COMPLETE'
            WHEN t.status='FINALIZING' AND t.finalize_deadline_at<=clock_timestamp() THEN 'FINALIZE_DEADLINE' END
            FROM tasks t LEFT JOIN worker_leases l ON l.attempt_id=t.current_attempt_id
            LEFT JOIN result_candidates c ON c.attempt_id=t.current_attempt_id
            LEFT JOIN remote_attempts a ON a.attempt_id=t.current_attempt_id
            LEFT JOIN execution_intents stop ON stop.attempt_id=t.current_attempt_id AND stop.operation='STOP_ATTEMPT'
            WHERE t.id=%s """,
            (grace, task_id),
        ).fetchone()


class ActivePoolFull(QueueFull):
    """The admitted task can remain queued while all active slots are held."""
