"""Task, lease and publication repositories enlisted in one PostgreSQL transaction."""

from __future__ import annotations

import json
import uuid

from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import (
    AttemptConflict,
    AttemptFenced,
    canonical_json,
    document_digest,
)
from local_platform.execution_capacity.resources import Resources
from .errors import AdmissionPaused, QueueFull
from .intents import IntentRepository
from .scheduling import SchedulingRepository, execution_source


class TaskRepository:
    def __init__(self, db):
        self.db = db

    def get(self, task_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        row = self.db.execute("SELECT * FROM tasks WHERE id=%s" + suffix, (task_id,)).fetchone()
        if row is None:
            raise KeyError("Task does not exist")
        return row

    def for_attempt(self, attempt_id, *, lock=True):
        suffix = " FOR UPDATE OF t" if lock else ""
        row = self.db.execute(
            """SELECT t.* FROM tasks t JOIN task_attempts a ON t.id=a.task_id
            WHERE a.attempt_id=%s""" + suffix,
            (attempt_id,),
        ).fetchone()
        if row is None:
            raise KeyError("Attempt does not have a task")
        return row

    @staticmethod
    def public(row):
        return {
            **{key: value for key, value in row.items() if key not in {"spec", "actor_id"}},
            "task_id": row["id"],
            "status_url": "/api/v2/tasks/" + row["id"],
        }

    def _serialize(self, identity):
        self.db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 3779))",
            (json.dumps(identity, separators=(",", ":")),),
        )

    def _replay(self, identity, digest):
        self._serialize(("submission", *identity))
        row = self.db.execute(
            """SELECT request_digest,receipt FROM submissions
            WHERE project_id=%s AND actor_id=%s AND operation=%s AND key=%s""",
            identity,
        ).fetchone()
        if row is None:
            return None
        if row["request_digest"] != digest:
            raise AttemptConflict("IDEMPOTENCY_CONFLICT")
        return row["receipt"]

    def _receipt(self, identity, digest, row):
        receipt = self.public(row)
        self.db.execute(
            """INSERT INTO submissions(project_id,actor_id,operation,key,request_digest,task_id,receipt)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (*identity, digest, row["id"], Jsonb(receipt)),
        )
        return receipt

    def attach_completed(self, identity, digest, task_id, attempt_id):
        """Bind a new command key to an already verified, published attempt."""
        previous = self._replay(identity, digest)
        if previous is not None and previous["task_id"] != task_id:
            raise AttemptConflict("IDEMPOTENCY_CONFLICT")
        task = self.get(task_id, lock=True)
        if (task["project_id"] != identity[0] or task["actor_id"] != identity[1]
                or task["status"] != "SUCCEEDED" or task["desired_state"] != "RUN"
                or task["current_attempt_id"] != attempt_id or not self.db.execute(
                    "SELECT 1 FROM publications WHERE task_id=%s AND attempt_id=%s AND result_slot='execution-output'",
                    (task_id, attempt_id)).fetchone()):
            raise AttemptFenced("Completed preflight is no longer published")
        if previous is None:
            self._receipt(identity, digest, task)

    def event(self, row, kind, payload):
        event = self.db.execute(
            """INSERT INTO task_events(task_id,revision,event_type,payload)
            VALUES(%s,%s,%s,%s) RETURNING event_id""",
            (row["id"], row["revision"], kind, Jsonb(payload)),
        ).fetchone()
        self.db.execute("INSERT INTO outbox(event_id) VALUES(%s)", (event["event_id"],))

    def _quota(self, project):
        rows = self.db.execute(
            """SELECT * FROM queue_limits WHERE (category='global' AND name='global')
            OR (category='project' AND name=%s) ORDER BY category,name FOR UPDATE""",
            (project,),
        ).fetchall()
        if len(rows) != 2 or any(not r["accepting"] for r in rows):
            raise AdmissionPaused("ADMISSION_PAUSED")
        if any(r["queued"] >= r["capacity"] for r in rows):
            raise QueueFull("QUEUE_FULL")
        return min(r["queue_wait_seconds"] for r in rows)

    def _count(self, project, delta):
        for category, name in (("global", "global"), ("project", project)):
            self.db.execute(
                "UPDATE queue_limits SET queued=queued+%s WHERE category=%s AND name=%s",
                (delta, category, name),
            )

    def accept(self, project, actor, key, scope, source_id, request, *, operation="submit"):
        identity = (project, actor, operation, key)
        digest = document_digest({"scope": scope, "run_id": source_id, **request})
        # The synchronous compatibility path locks this source before checking its receipt as well.
        if project == "default":
            self.db.execute(
                "INSERT INTO remote_runs(scope,run_id) VALUES(%s,%s) ON CONFLICT DO NOTHING", (scope, source_id)
            )
            self.db.execute("SELECT 1 FROM remote_runs WHERE scope=%s AND run_id=%s FOR UPDATE", (scope, source_id))
        previous = self._replay(identity, digest)
        if previous is not None:
            return previous
        self._serialize(("source", project, scope, source_id))
        row = self.db.execute(
            "SELECT * FROM tasks WHERE project_id=%s AND scope=%s AND source_id=%s", (project, scope, source_id)
        ).fetchone()
        if row is not None:
            if row["spec_digest"] != digest:
                raise AttemptConflict("Task already has a different frozen execution request")
            return self._receipt(identity, digest, row)
        if self.db.execute(
            "SELECT 1 FROM historical_attempts WHERE scope=%s AND run_id=%s LIMIT 1", (scope, source_id)
        ).fetchone():
            raise AttemptConflict("This execution identity belongs to frozen pre-migration history")
        from local_platform.persistence.business_queue import current_owner, current_work, current_reservation

        parent = current_work()
        if parent is not None:
            authorized = self.db.execute(
                """SELECT id FROM business_work WHERE id=%s AND project_id=%s AND claimed_by=%s
                AND state IN ('DISPATCHED','ACTIVE') FOR UPDATE""", (parent, project, current_owner())
            ).fetchone()
            if not authorized:
                raise AttemptFenced("Business work is no longer authorized to dispatch")
        reserve = current_reservation()
        if reserve is None:
            seconds = self._quota(project)
            seconds = min(seconds, request.get("profile_snapshot", {}).get("budgets", {}).get("queue_wait_seconds", seconds))
            deadline = self.db.execute("SELECT clock_timestamp()+make_interval(secs=>%s)", (seconds,)).fetchone()[0]
            self._count(project, 1)
        else:
            if parent is None:
                slot = self.db.execute(
                    "SELECT * FROM consume_public_input(%s,%s,%s,%s)", (reserve, project, "task:" + scope, source_id)
                ).fetchone()
            else:
                slot = self.db.execute(
                    """DELETE FROM input_reservations WHERE id=%s AND project_id=%s AND lane=%s AND source_id=%s
                AND parent_work_id IS NOT DISTINCT FROM %s::uuid AND deadline_at>clock_timestamp()
                    RETURNING deadline_at""", (reserve, project, "task:" + scope, source_id, parent)
                ).fetchone()
            if slot is None:
                raise AttemptConflict("QUEUE_DEADLINE_OR_RESERVATION_LOST")
            deadline = slot[0]
        target = str(uuid.uuid4())
        pool = "gpu" if Resources.from_dict(request["requirements"]).gpu_count else "cpu"
        row = self.db.execute(
            """INSERT INTO tasks(id,project_id,actor_id,scope,source_id,result_kind,status,pool_id,
            spec,spec_digest,profile_digest,queue_deadline_at,parent_work_id)
            VALUES(%s,%s,%s,%s,%s,'ARTIFACT','QUEUED',%s,%s,%s,%s,%s,%s)
            RETURNING *""",
            (
                target,
                project,
                actor,
                scope,
                source_id,
                pool,
                canonical_json(request).decode(),
                digest,
                request["profile_sha256"],
                deadline,
                parent,
            ),
        ).fetchone()
        if project != "default":
            self.db.execute(
                "INSERT INTO remote_runs(scope,run_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                (scope, execution_source(row)),
            )
        self.event(row, "ACCEPTED", {})
        return self._receipt(identity, digest, row)

    def bind(self, task_id, attempt, *, startup_seconds):
        row = self.get(task_id, lock=True)
        if row["current_attempt_id"] == attempt["attempt_id"]:
            return row
        if row["status"] != "QUEUED" or row["desired_state"] != "RUN":
            raise AttemptConflict("Task is no longer queued")
        if self.db.execute(
            "SELECT clock_timestamp() >= %s::timestamptz AS expired", (row["queue_deadline_at"],)
        ).fetchone()["expired"]:
            raise AttemptConflict("QUEUE_DEADLINE")
        # reserve_active still holds the pool lock. Copy only this profile's calibrated nodes.
        self.db.execute(
            """INSERT INTO task_attempts(task_id,attempt_no,attempt_id,gpu_node_bindings)
            SELECT %s,COALESCE(max(attempt_no),0)+1,%s,
                   (SELECT gpu_node_bindings -> %s::text FROM execution_pools WHERE id=%s)
            FROM task_attempts WHERE task_id=%s""",
            (task_id, attempt["attempt_id"], row["profile_digest"], row["pool_id"], task_id),
        )
        self.db.execute("UPDATE remote_attempts SET task_id=%s WHERE attempt_id=%s", (task_id, attempt["attempt_id"]))
        self._count(row["project_id"], -1)
        row = self.db.execute(
            """UPDATE tasks SET current_attempt_id=%s,status='STARTING',
            startup_deadline_at=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s RETURNING *""",
            (attempt["attempt_id"], startup_seconds, task_id),
        ).fetchone()
        self.event(
            row,
            "ATTEMPT_BOUND",
            {"attempt_id": attempt["attempt_id"], "fencing_token": attempt["fencing_token"]},
        )
        return row

    def requeue(self, row, previous):
        if (
            row["status"] not in {"FAILED", "CANCELLED", "EXPIRED"}
            or (
                previous is not None
                and (not previous["cleanup_complete"] or row["current_attempt_id"] != previous["attempt_id"])
            )
            or (previous is None and row["current_attempt_id"] is not None)
            or self.db.execute(
                "SELECT 1 FROM task_attempts WHERE task_id=%s AND NOT reclaimed", (row["id"],)
            ).fetchone()
        ):
            raise AttemptConflict("Retry requires the terminal task and its confirmed previous attempt")
        if self.db.execute("SELECT 1 FROM publications WHERE task_id=%s", (row["id"],)).fetchone():
            raise AttemptConflict("RESULT_ALREADY_COMMITTED")
        seconds = self._quota(row["project_id"])
        budget = json.loads(row["spec"]).get("profile_snapshot", {}).get("budgets", {})
        seconds = min(seconds, budget.get("queue_wait_seconds", seconds))
        self._count(row["project_id"], 1)
        row = self.db.execute(
            "SELECT * FROM requeue_terminal_task(%s,%s,%s)", (row["id"], row["revision"], seconds)
        ).fetchone()
        if row is None:
            raise AttemptConflict("RETRY_NOT_RECLAIMED")
        self.event(row, "RETRY_QUEUED", {"previous_attempt_id": previous["attempt_id"] if previous else None})
        return row

    def retry(self, task_id, *, expected_revision, key, project, actor):
        identity = (project, actor, "retry", key)
        digest = document_digest({"task": task_id, "revision": expected_revision})
        replay = self._replay(identity, digest)
        if replay is not None:
            return replay
        task = self.get(task_id, lock=True)
        if task["project_id"] != project:
            raise KeyError("Task does not exist")
        if task["revision"] != expected_revision:
            raise AttemptConflict("REVISION_CONFLICT")
        if self.db.execute("SELECT 1 FROM publications WHERE task_id=%s", (task_id,)).fetchone():
            raise AttemptConflict("RESULT_ALREADY_COMMITTED")
        previous = self.db.execute(
            "SELECT attempt_id,cleanup_complete FROM remote_attempts WHERE attempt_id=%s", (task["current_attempt_id"],)
        ).fetchone()
        row = self.requeue(task, previous)
        return self._receipt(identity, digest, row)

    def expire_queued(self, task):
        expired = self.db.execute(
            """UPDATE tasks SET status='EXPIRED',desired_state='CANCEL',stop_reason='QUEUE_DEADLINE'
            WHERE id=%s AND status='QUEUED' AND queue_deadline_at<=clock_timestamp() RETURNING *""",
            (task["id"],),
        ).fetchone()
        if expired is None:
            return False
        self._count(task["project_id"], -1)
        self.event(expired, "QUEUE_EXPIRED", {})
        return True

    def cancel(
        self, task_id, *, expected_revision, key, project, actor,
        reason="USER_CANCELLED", operation="cancel", stop_attempt=None,
    ):
        identity = (project, actor, operation, key)
        digest = document_digest({"id": str(task_id), "revision": expected_revision, "reason": reason})
        replay = self._replay(identity, digest)
        if replay is not None:
            return replay, False
        row = self.get(task_id, lock=True)
        if row["project_id"] != project:
            raise KeyError("Task does not exist")
        if row["status"] == "SUCCEEDED":
            raise AttemptConflict("RESULT_ALREADY_COMMITTED")
        if row["revision"] != expected_revision:
            raise AttemptConflict("REVISION_CONFLICT")
        if row["desired_state"] == "CANCEL" or row["status"] in {"FAILED", "EXPIRED", "CANCELLED"}:
            return self._receipt(identity, digest, row), False
        queued = row["status"] == "QUEUED"
        if queued:
            self._count(project, -1)
        row = self.db.execute(
            """UPDATE tasks SET desired_state='CANCEL',status=%s,stop_reason=%s
            WHERE id=%s RETURNING *""",
            ("CANCELLED" if queued else "CANCELLING", reason, task_id),
        ).fetchone()
        self.event(row, "CANCEL_REQUESTED", {"reason": reason})
        if row["current_attempt_id"] and stop_attempt is not None:
            # A prepared attempt can be reclaimed in this transaction. Seal the
            # command receipt after that transition so its revision can be reused.
            stop_attempt(row["current_attempt_id"])
            row = self.get(task_id)
        return self._receipt(identity, digest, row), True

    def transition(self, task_id, state, event_type, *, run_seconds=None, finalize_seconds=None):
        row = self.get(task_id, lock=True)
        if row["status"] == state:
            return row
        row = self.db.execute(
            """UPDATE tasks SET status=%s,
            run_deadline_at=CASE WHEN %s::integer IS NULL THEN run_deadline_at ELSE clock_timestamp()+make_interval(secs=>%s) END,
            finalize_deadline_at=CASE WHEN %s::integer IS NULL THEN finalize_deadline_at ELSE clock_timestamp()+make_interval(secs=>%s) END
            WHERE id=%s RETURNING *""",
            (state, run_seconds, run_seconds, finalize_seconds, finalize_seconds, task_id),
        ).fetchone()
        self.event(row, event_type, {"attempt_id": row["current_attempt_id"]})
        return row


class LeaseRepository:
    def __init__(self, db):
        self.db = db

    def timing(self, attempt_id):
        return self.db.execute(
            """WITH observed AS MATERIALIZED (SELECT clock_timestamp() AS server_time)
            SELECT state,server_time,expires_at,
            greatest(0,extract(epoch FROM expires_at-server_time))::double precision AS remaining_seconds
            FROM worker_leases CROSS JOIN observed WHERE attempt_id=%s""",
            (attempt_id,),
        ).fetchone()

    def grant(self, attempt, token_hash, *, seconds):
        self.db.execute(
            """INSERT INTO worker_leases(attempt_id,pod_uid,token_hash,state,expires_at,last_heartbeat_at)
            VALUES(%s,%s,%s,'ACTIVE',clock_timestamp()+make_interval(secs=>%s),clock_timestamp())
            ON CONFLICT(attempt_id) DO NOTHING""",
            (attempt["attempt_id"], attempt["pod_uid"], token_hash, seconds),
        )
        self.check(attempt, token_hash)

    def check(self, attempt, token_hash):
        row = self.db.execute(
            """SELECT 1 FROM worker_leases WHERE attempt_id=%s AND pod_uid=%s AND token_hash=%s
            AND state='ACTIVE' AND expires_at>clock_timestamp()""",
            (attempt["attempt_id"], attempt["pod_uid"], token_hash),
        ).fetchone()
        if row is None:
            raise AttemptFenced("LEASE_EXPIRED_OR_FENCED")

    def renew(self, attempt, token_hash, *, seconds):
        row = self.db.execute(
            """UPDATE worker_leases SET last_heartbeat_at=clock_timestamp(),
            expires_at=clock_timestamp()+make_interval(secs=>%s) WHERE attempt_id=%s AND pod_uid=%s AND token_hash=%s
            AND state='ACTIVE' AND expires_at>clock_timestamp() RETURNING attempt_id""",
            (seconds, attempt["attempt_id"], attempt["pod_uid"], token_hash),
        ).fetchone()
        if row is None:
            raise AttemptFenced("LEASE_EXPIRED_OR_FENCED")

    def stop(self, attempt_id, state):
        self.db.execute("UPDATE worker_leases SET state=%s WHERE attempt_id=%s AND state='ACTIVE'", (state, attempt_id))


class PublicationRepository:
    def __init__(self, db):
        self.db = db

    def candidate(self, task, attempt, *, exit_seconds):
        result = attempt["result"]
        descriptor = result.get("artifacts") or {}
        from ..artifacts import OBJECT_SCHEMA
        upload_id = None
        payload = attempt["envelope"]["payload"]
        if payload.get("schema") == OBJECT_SCHEMA:
            from ..artifact_store.repository import parse_ref
            artifact,revision = parse_ref(result.get("artifact_ref"),task["project_id"])
            row = self.db.execute("""SELECT u.id FROM artifact_uploads u JOIN artifact_revisions r ON r.upload_id=u.id
                WHERE u.project_id=%s AND u.artifact_id=%s AND u.artifact_revision=%s AND u.state='SEALED'
                AND u.provenance_kind='ATTEMPT' AND u.task_id=%s AND u.attempt_id=%s AND u.attempt_fence=%s
                AND u.pod_uid=%s AND r.manifest_sha256=%s AND u.provenance->>'input_manifest_sha256'=%s""",
                (task["project_id"],artifact,revision,task["id"],attempt["attempt_id"],attempt["fencing_token"],
                 attempt["pod_uid"],result.get("artifact_manifest_sha256"),payload["input_manifest_sha256"])).fetchone()
            if row is None:
                raise AttemptFenced("Candidate requires this Pod's sealed object revision")
            upload_id=row["id"]
        elif "artifact_ref" in result or "artifact_manifest_sha256" in result:
            raise AttemptFenced("Object-backed completion differs from the task's frozen storage contract")
        self.db.execute(
            """INSERT INTO result_candidates(attempt_id,task_id,pod_uid,attempt_fence,result_digest,
            outcome,manifest_digest,receipt_revision,exit_deadline_at,artifact_upload_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),%s)
            ON CONFLICT(attempt_id) DO NOTHING""",
            (
                attempt["attempt_id"],
                task["id"],
                attempt["pod_uid"],
                attempt["fencing_token"],
                attempt["result_sha256"],
                result["status"],
                descriptor.get("sha256"),
                task["revision"],
                exit_seconds,
                upload_id,
            ),
        )

    def commit(self, task, attempt, manifest, checksum):
        if (
            task["desired_state"] != "RUN"
            or task["current_attempt_id"] != attempt["attempt_id"]
            or not attempt["cleanup_complete"]
            or attempt["state"] != "succeeded"
            or attempt["cancelled_at"]
        ):
            raise AttemptFenced("Worker no longer owns publication")
        row = self.db.execute(
            """SELECT * FROM result_candidates WHERE attempt_id=%s AND task_id=%s
            AND pod_uid=%s AND attempt_fence=%s AND result_digest=%s AND manifest_digest=%s
            AND outcome IN ('succeeded','completed')""",
            (
                attempt["attempt_id"],
                task["id"],
                attempt["pod_uid"],
                attempt["fencing_token"],
                attempt["result_sha256"],
                checksum,
            ),
        ).fetchone()
        if row is None:
            raise AttemptFenced("No matching successful candidate for this verified manifest")
        existing = self.db.execute(
            "SELECT * FROM publications WHERE task_id=%s AND result_slot='execution-output'", (task["id"],)
        ).fetchone()
        if existing is not None:
            if existing["attempt_id"] != attempt["attempt_id"] or existing["manifest_digest"] != checksum:
                raise AttemptFenced("A different result was already committed")
            return existing
        self.db.execute(
            """INSERT INTO artifact_manifests(digest,manifest,byte_count,file_count)
            VALUES(%s,%s,%s,%s) ON CONFLICT(digest) DO NOTHING""",
            (checksum, Jsonb(manifest), manifest["size_bytes"], len(manifest["files"])),
        )
        complete = TaskRepository(self.db).transition(task["id"], "SUCCEEDED", "RESULT_COMMITTED")
        publication = self.db.execute(
            """INSERT INTO publications(task_id,result_slot,attempt_id,manifest_digest,commit_revision,artifact_upload_id)
            VALUES(%s,'execution-output',%s,%s,%s,%s) RETURNING *""",
            (task["id"], attempt["attempt_id"], checksum, complete["revision"],row["artifact_upload_id"]),
        ).fetchone()
        if row["artifact_upload_id"] is not None:
            promoted = self.db.execute(
                "UPDATE artifact_uploads SET state='COMMITTED' WHERE id=%s AND state='SEALED' RETURNING id",
                (row["artifact_upload_id"],)).fetchone()
            if promoted is None:
                raise AttemptFenced("Verified candidate is no longer eligible for publication")
        return publication


class UnitOfWork:
    """All repositories use the transaction opened by the owning attempt store."""

    def __init__(self, db):
        self.tasks = TaskRepository(db)
        self.intents = IntentRepository(db)
        self.scheduler = SchedulingRepository(db)
        self.leases = LeaseRepository(db)
        self.publications = PublicationRepository(db)
