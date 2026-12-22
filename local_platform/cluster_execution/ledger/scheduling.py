"""PostgreSQL scheduling policy for qualified remote tasks and their stage deadlines."""

import json

from local_platform.cluster_execution.models import AttemptConflict
from .errors import AdmissionPaused, QueueFull


# Count an attempt once for the whole pool. Until reclamation, older attempts
# without a single pinned destination may still consume capacity on any eligible node.
_OCCUPANCY = """
    WITH active AS MATERIALIZED (
        SELECT t.pool_id, a.gpu_node_bindings AS bindings, execution_pool_slots(t.spec) AS slots,
               t.spec::jsonb #>> '{profile_snapshot,gpu_class,sharing}' = 'paired-time-slicing' AS paired
        FROM task_attempts a JOIN tasks t ON t.id=a.task_id WHERE NOT a.reclaimed
    ), occupied AS (
        SELECT pool_id, sum(slots) AS total, count(*) FILTER (WHERE paired) AS paired,
               coalesce(sum(slots) FILTER (WHERE bindings IS NULL),0) AS unplaced
        FROM active GROUP BY pool_id
    ), per_node AS MATERIALIZED (
        SELECT name, sum(slots) AS used FROM active
        CROSS JOIN LATERAL jsonb_object_keys(bindings) AS nodes(name)
        WHERE pool_id='gpu' GROUP BY name
    )
"""

# A one-slot node can host one individually verified Pod, even if it needs
# two physical devices. Global quotas still charge the whole profile.
_AVAILABLE = """
    WITH budgets AS MATERIALIZED (
        SELECT name, CASE WHEN jsonb_typeof(allocation.limits -> name)='number'
                            AND (allocation.limits ->> name) ~ '^[1-9][0-9]*$'
                          THEN (allocation.limits ->> name)::numeric END AS capacity
        FROM jsonb_object_keys(CASE WHEN jsonb_typeof(allocation.nodes)='object'
                                   THEN allocation.nodes END) AS nodes(name)
    )
    SELECT budget.name FROM budgets budget
    LEFT JOIN per_node n ON n.name=budget.name
    WHERE NOT EXISTS (SELECT 1 FROM budgets WHERE capacity IS NULL)
      AND budget.capacity >= least(budget.capacity, allocation.demand) + coalesce(n.used,0) + coalesce(o.unplaced,0)
"""


def execution_source(task):
    # Legacy invocations used the business source ID before project-scoped admission existed.
    return task["source_id"] if task["project_id"] == "default" else "project-task-" + str(task["id"])


class SchedulingRepository:
    def __init__(self, db):
        self.db = db

    def next_task(self):
        # Lock the source before the task, in the same order as worker callbacks and cancellation.
        # Count unreclaimed reservations once. A waiting shared Pod cannot
        # occupy slots on a whole-device node or block its queued work.
        return self.db.execute(_OCCUPANCY + """
            SELECT t.* FROM tasks t
            JOIN remote_runs r ON (r.scope,r.run_id)=(t.scope,CASE WHEN t.project_id='default' THEN t.source_id
                                                    ELSE 'project-task-' || t.id::text END)
            JOIN queue_limits q ON q.category='project' AND q.name=t.project_id
            JOIN execution_pools p ON p.id=t.pool_id
            LEFT JOIN occupied o ON o.pool_id=p.id
            CROSS JOIN LATERAL (
                SELECT t.spec::jsonb #>> '{profile_snapshot,gpu_class,sharing}' = 'paired-time-slicing' AS paired,
                       p.gpu_node_bindings -> t.profile_digest AS nodes, p.gpu_node_slots AS limits,
                       CASE WHEN p.serial_gpu THEN 1 ELSE execution_pool_slots(t.spec) END AS demand
            ) allocation
            WHERE t.status='QUEUED' AND t.desired_state='RUN' AND t.queue_deadline_at>clock_timestamp()
            AND storage_admission_open()
            AND (t.profile_digest=ANY(p.gpu_profile_digests) OR
                 (p.gpu_profile_digests IS NULL AND allocation.paired IS NOT TRUE))
            AND (p.gpu_node_bindings IS NULL OR EXISTS (""" + _AVAILABLE + """))
            AND p.active_capacity >= allocation.demand + coalesce(o.total,0)
            AND (p.id <> 'gpu' OR
                 CASE WHEN allocation.paired THEN p.paired_gpu_capacity >= allocation.demand + coalesce(o.paired,0)
                      ELSE p.exclusive_gpu_capacity IS NULL OR
                           p.exclusive_gpu_capacity >= allocation.demand + coalesce(o.total-o.paired,0) END)
            ORDER BY q.service_index,
                t.priority+least(32,floor(extract(epoch FROM clock_timestamp()-coalesce(t.enqueued_at,t.created_at))/60)) DESC,
                coalesce(t.enqueued_at,t.created_at), t.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED""").fetchone()

    def _available(self, pool):
        # The pool row has already been locked for a dispatch. Read reservations
        # in a fresh statement so a concurrent dispatch that just committed is visible.
        return self.db.execute(_OCCUPANCY + """
            SELECT coalesce(o.total,0) AS total_slots, coalesce(o.paired,0) AS paired_slots,
                   (""" + _AVAILABLE + """
                    ORDER BY coalesce(n.used,0), budget.capacity, budget.name LIMIT 1) AS destination
            FROM (VALUES (%s::jsonb, %s::jsonb, %s::int)) allocation(nodes,limits,demand)
            LEFT JOIN occupied o ON o.pool_id='gpu'""",
            (json.dumps(pool["fitting_nodes"]), json.dumps(pool["limits"]), pool["demand"]),
        ).fetchone()

    def pool_blocker(self, task, *, lock=False):
        """Give the same reason a direct reservation would return."""
        return self._allocation(task, lock=lock)[0]

    def _allocation(self, task, *, lock):
        """Check the frozen profile and, on calibrated nodes, choose one whole destination."""
        pool = self.db.execute(
            "SELECT active_capacity,gpu_profile_digests,exclusive_gpu_capacity,paired_gpu_capacity,"
            "storage_admission_open() AS storage_ok,gpu_node_bindings IS NOT NULL AS calibrated,"
            "gpu_node_bindings -> %s::text AS fitting_nodes,gpu_node_slots AS limits,"
            "CASE WHEN serial_gpu THEN 1 ELSE execution_pool_slots(%s) END AS demand "
            "FROM execution_pools WHERE id=%s"
            + (" FOR UPDATE" if lock else ""), (task["profile_digest"], task["spec"], task["pool_id"]),
        ).fetchone()
        if pool is None:
            raise AttemptConflict("Execution pool is not configured")
        if not pool["storage_ok"]:
            return "STORAGE_ADMISSION_PAUSED", None
        allowed = pool["gpu_profile_digests"]
        if allowed is not None and task["profile_digest"] not in allowed:
            return "GPU_PROFILE_NOT_SIZED", None
        if pool["calibrated"] and (not isinstance(pool["fitting_nodes"], dict) or not pool["fitting_nodes"]):
            return "GPU_PROFILE_NOT_SIZED", None
        paired, limit = False, None
        if task["pool_id"] == "gpu":
            profile = json.loads(task["spec"]).get("profile_snapshot") or {}
            paired = (profile.get("gpu_class") or {}).get("sharing") == "paired-time-slicing"
            limit = pool["paired_gpu_capacity" if paired else "exclusive_gpu_capacity"]
            if paired and (allowed is None or limit is None):
                return "GPU_PROFILE_NOT_SIZED", None
            if pool["demand"] > pool["active_capacity"] or (limit is not None and pool["demand"] > limit):
                return "POOL_CAPACITY_INSUFFICIENT", None
        binding = None
        if pool["calibrated"]:
            if not isinstance(pool["limits"], dict) or any(
                    type(pool["limits"].get(name)) is not int or pool["limits"][name] < 1
                    for name in pool["fitting_nodes"]):
                return "GPU_PROFILE_NOT_SIZED", None
            used = self._available(pool)
            target = used["destination"]
            if target is None:
                return "ACTIVE_POOL_FULL", None
            binding = {target: pool["fitting_nodes"][target]}
        else:
            used = self.db.execute(_OCCUPANCY + """
                SELECT coalesce(sum(slots),0) AS total_slots, count(*) FILTER (WHERE paired) AS paired_slots
                FROM active WHERE pool_id=%s""", (task["pool_id"],),
            ).fetchone()
        total, shared = used["total_slots"], used["paired_slots"]
        occupied = shared if paired else total - shared
        if (total + pool["demand"] > pool["active_capacity"]
                or (limit is not None and occupied + pool["demand"] > limit)):
            return "ACTIVE_POOL_FULL", None
        return None, binding

    def reserve_active(self, task):
        blocker, binding = self._allocation(task, lock=True)
        if blocker == "STORAGE_ADMISSION_PAUSED":
            raise AdmissionPaused(blocker)
        if blocker:
            raise ActivePoolFull(blocker)
        return binding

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
    """Keep the task queued while the pool cannot serve its frozen profile."""
