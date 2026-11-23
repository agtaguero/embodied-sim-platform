"""Read-only Prometheus gauges for the current authority and replica."""

from contextlib import closing
import time

from local_platform.cluster_execution.artifact_store.cache import cache_root, limits
from local_platform.persistence.postgres import connect


def render(controller):
    lines = []

    def emit(metric, value, **labels):
        # All label values come from controlled SQL states, a fixed lane allowlist or watch resource kinds.
        tags = ",".join(f'{key}="{val}"' for key, val in sorted(labels.items()))
        name = "sim_platform_" + metric + ("{" + tags + "}" if tags else "")
        lines.append(f"{name} {int(value) if isinstance(value, bool) else value}")

    health = controller.health()
    emit("orchestrator_ready", health["ready"])
    emit("orchestrator_primary", health["role"] == "primary")
    emit("reconcile_rate_limited_total", controller.service.rate_limited)
    emit("reconcile_retrying_attempts", len(controller.service.retry_deadlines))
    for kind, values in health.get("watch", {}).items():
        for name in ("relists", "disconnects", "objects"):
            emit("watch_" + name, values[name], resource=kind)
    low, high, free = limits(cache_root(controller.executor.store.directory))
    emit("replica_cache_low_bytes", low)
    emit("replica_cache_high_bytes", high)
    emit("replica_filesystem_free_bytes", free)
    started = time.monotonic()
    with closing(connect(controller.executor.store.database.credential, connect_timeout=3)) as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='3s'")
        epoch, remaining = db.execute("""SELECT epoch,CASE WHEN expires_at>clock_timestamp()
            THEN extract(epoch FROM expires_at-clock_timestamp()) ELSE 0 END FROM controller_leases WHERE singleton""").fetchone()
        emit("controller_epoch", epoch)
        emit("controller_lease_remaining_seconds", remaining)
        for status, count in db.execute("SELECT status,count(*) FROM tasks GROUP BY status ORDER BY status"):
            emit("tasks", count, phase=status)
        for lane, count, age, remaining in db.execute("""SELECT CASE WHEN lane IN
            ('run','generation','external-validation','qualification','acquisition','composition','batch','capture')
            THEN lane ELSE 'other' END,count(*),extract(epoch FROM clock_timestamp()-min(enqueued_at)),
            extract(epoch FROM min(queue_deadline_at)-clock_timestamp())
            FROM business_work WHERE state='QUEUED' GROUP BY 1 ORDER BY 1"""):
            emit("business_queued", count, lane=lane)
            emit("business_oldest_queue_seconds", age, lane=lane)
            emit("business_queue_deadline_remaining_seconds", remaining, lane=lane)
        for phase, count, age in db.execute("""SELECT status,count(*),extract(epoch FROM clock_timestamp()-min(updated_at))
            FROM tasks WHERE status IN ('QUEUED','STARTING','RUNNING','FINALIZING','CANCELLING','RECOVERY_REQUIRED')
            GROUP BY status ORDER BY status"""):
            emit("oldest_task_phase_seconds", age, phase=phase)
        lease_count, min_lease = db.execute("""SELECT count(*),coalesce(extract(epoch FROM min(expires_at)-clock_timestamp()),0)
            FROM worker_leases WHERE state='ACTIVE'""").fetchone()
        emit("worker_leases_active", lease_count)
        emit("worker_lease_min_remaining_seconds", min_lease)
        unconfirmed, gc, age = db.execute("""SELECT count(*) FILTER(WHERE cleanup_complete=0 AND cancelled_at IS NOT NULL),
            count(*) FILTER(WHERE cleanup_complete=1 AND objects_cleaned=0),
            coalesce(extract(epoch FROM clock_timestamp()-min(cleanup_at) FILTER(WHERE cleanup_complete=1 AND objects_cleaned=0)),0)
            FROM remote_attempts WHERE objects_cleaned=0""").fetchone()
        emit("unconfirmed_stops", unconfirmed)
        emit("object_cleanup_pending_attempts", gc)
        emit("oldest_object_cleanup_seconds", age)
        for state, count, size in db.execute("""SELECT state,count(*),coalesce(sum(declared_bytes),0)
            FROM artifact_uploads WHERE state IN ('OPEN','SEALED') GROUP BY state ORDER BY state"""):
            emit("pending_uploads", count, state=state)
            emit("pending_upload_declared_bytes", size, state=state)
        count, delay = db.execute("""SELECT count(*),coalesce(max(extract(epoch FROM p.created_at-c.accepted_at)),0)
            FROM publications p JOIN result_candidates c ON c.attempt_id=p.attempt_id
            WHERE p.created_at>=clock_timestamp()-interval '15 minutes'""").fetchone()
        emit("publications_last_15m", count)
        emit("max_publication_seconds_last_15m", delay)
        emit("database_connections", db.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()").fetchone()[0])
    emit("metrics_database_read_seconds", time.monotonic() - started)
    return ("\n".join(lines) + "\n").encode()
