"""Durable readiness and one member submission bound to the same task, lease and Pod."""
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import document_digest


READY, SUBMIT, FIRST = "EVALUATION_READY", "EVALUATION_SUBMITTED", "EVALUATION_FIRST_ACTION"


def _events(db, task):
    rows = db.execute("""SELECT operation AS event_type,created_at,receipt AS payload FROM submissions
        WHERE project_id=%s AND actor_id='native-warmup' AND operation IN (%s,%s,%s)
          AND key=%s AND task_id=%s""",
        (task["project_id"], READY, SUBMIT, FIRST, task["current_attempt_id"], task["id"])).fetchall()
    return {row["event_type"]: row for row in rows}


def _record(work, task, kind, payload):
    # The caller holds the same task/attempt lock as cancellation and the worker grant.
    work.tasks.db.execute("""INSERT INTO submissions(project_id,actor_id,operation,key,request_digest,task_id,receipt)
        VALUES (%s,'native-warmup',%s,%s,%s,%s,%s)""",
        (task["project_id"], kind, task["current_attempt_id"], document_digest(payload), task["id"], Jsonb(payload)))


def _identity(attempt):
    return {k: attempt[k] for k in ("run_id", "attempt_id", "fencing_token", "pod_uid")}


def _expire(work, task):
    work.tasks.cancel(task["id"], expected_revision=task["revision"], project=task["project_id"],
                      actor="scheduler", key=task["current_attempt_id"], reason="WARMUP_IDLE_EXPIRED",
                      operation="expire_evaluation_warmup")


def _deadline(events, seconds):
    return datetime.fromisoformat(events[READY]["created_at"]) + timedelta(seconds=seconds)


def heartbeat(work, task, attempt, report, seconds):
    db = work.tasks.db
    identity = _identity(attempt)
    events = _events(db, task)
    if report.get("ready") and READY not in events:
        if task["current_attempt_id"] != attempt["attempt_id"] or attempt["state"] != "running":
            raise ValueError("Stale evaluation readiness report")
        _record(work, task, READY, identity)
        events = _events(db, task)
    if SUBMIT not in events:
        if READY in events and db.execute("SELECT clock_timestamp() >= %s", (_deadline(events, seconds),)).fetchone()[0]:
            _expire(work, task)
            return {"cancel_requested": True}
        if report.get("first"):
            raise ValueError("Native action was reported before member submission")
        return {}
    first = report.get("first")
    if first and FIRST not in events:
        if (set(first) != {"applied_ns", "width", "action_sha256"} or type(first["applied_ns"]) is not int
                or first["applied_ns"] <= 0 or first["width"] not in (7, 12, 14)
                or not re.fullmatch("[0-9a-f]{64}", first["action_sha256"])):
            raise ValueError("Missing first applied action evidence")
        _record(work, task, FIRST, {**identity, **first})
    return {"warmup_activation": identity}


def recorded_timing(store, run_id):
    with store.unit_of_work(read_only=True):
        row = store.db.execute("""SELECT s.receipt->'browser_timing' AS browser, f.receipt AS first
            FROM tasks t JOIN submissions s ON s.task_id=t.id AND s.project_id=t.project_id
            JOIN submissions f ON f.task_id=t.id AND f.project_id=t.project_id AND f.key=s.key
            WHERE t.project_id='default' AND t.scope='native' AND t.source_id=%s
              AND s.actor_id='native-warmup' AND f.actor_id='native-warmup' AND s.operation=%s AND f.operation=%s
            ORDER BY f.created_at DESC LIMIT 1""", (run_id, SUBMIT, FIRST)).fetchone()
    if not row or not row["browser"]:
        return None
    browser = row["browser"]
    click_to_action = row["first"]["applied_ns"] / 1e6 - browser["click_ms"]
    return {"click_to_action_ms": round(click_to_action, 2), "selection_to_action_ms":
            round(click_to_action + browser["selection_to_click_ms"], 2), "clock_error_ms": browser["clock_error_ms"]}


def member_status(store, run_id, seconds, *, submit=False, browser_timing=None):
    # The project-scoped platform DB already resolved the execution, stream and run.
    with store.unit_of_work(read_only=True):
        bound = store.db.execute("""SELECT current_attempt_id FROM tasks
            WHERE project_id='default' AND scope='native' AND source_id=%s""", (run_id,)).fetchone()
    if not bound or not bound[0]:
        if submit:
            raise HTTPException(409, "评测尚未就绪")
        return {"stage": "queued", "run_id": run_id}
    attempt_id = bound[0]
    with store.unit_of_work(attempt_id=attempt_id if submit else None, read_only=not submit) as work:
        db = work.tasks.db
        task = work.tasks.for_attempt(attempt_id, lock=submit)
        if task["current_attempt_id"] != attempt_id or task["source_id"] != run_id:
            raise HTTPException(409, "预热任务身份已变化")
        attempt = store.get(attempt_id)
        if attempt["envelope"]["payload"]["invocation"].get("warmup") != {"idle_seconds": seconds}:
            raise HTTPException(409, "此任务未请求预热")
        events = _events(db, task)
        active = task["desired_state"] == "RUN" and task["status"] == "RUNNING" and attempt["state"] == "running"
        deadline = _deadline(events, seconds) if READY in events else None
        now = datetime.fromisoformat(db.execute("SELECT clock_timestamp()").fetchone()[0])
        leased = active and db.execute("""SELECT 1 FROM worker_leases WHERE attempt_id=%s AND pod_uid=%s
                AND state='ACTIVE' AND expires_at>clock_timestamp()""", (attempt_id, attempt["pod_uid"])).fetchone()
        if submit and SUBMIT not in events:
            if not leased or deadline is None or now >= deadline:
                raise HTTPException(409, "预热尚未就绪、已超时或 GPU 已回收")
            document = _identity(attempt)
            if browser_timing is not None:
                document["browser_timing"] = browser_timing
            _record(work, task, SUBMIT, document)
            events = _events(db, task)
        if FIRST in events:
            stage = "first_action"
        elif task["desired_state"] != "RUN":
            stage = "expired" if task["stop_reason"] == "WARMUP_IDLE_EXPIRED" else "cancelled"
        elif not active and task["status"] not in {"QUEUED","STARTING","RUNNING"}:
            stage = "expired" if task["stop_reason"] == "WARMUP_IDLE_EXPIRED" else task["status"].lower()
        elif SUBMIT in events:
            stage = "submitted"
        elif deadline and now >= deadline:
            stage = "expired"
        elif deadline:
            stage = "ready" if leased else "waiting_for_lease"
        else:
            progress = attempt.get("progress") or {}
            stage = (progress.get("warmup") or {}).get("stage") or progress.get("phase") or task["status"].lower()
        return {"run_id": run_id, "stage": stage, "server_now": now.isoformat(), "attempt_id": attempt_id, "pod_uid": attempt["pod_uid"],
                "idle_seconds": seconds, "ready_at": events[READY]["created_at"] if READY in events else None,
                "expires_at": deadline, "submitted_at": events[SUBMIT]["created_at"] if SUBMIT in events else None,
                "first_action": events[FIRST]["payload"] if FIRST in events else None}
