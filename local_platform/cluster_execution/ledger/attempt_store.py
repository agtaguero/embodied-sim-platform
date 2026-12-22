"""Enlist the existing cluster invocation, callback and sealed-output paths in PostgreSQL."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json

from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import (
    AttemptConflict,
    AttemptFenced,
    ObservationPending,
    PodAlreadyBound,
    document_digest,
)
from local_platform.cluster_execution.store import AttemptStore
from .task_repository import UnitOfWork
from .scheduling import ActivePoolFull, execution_source


class PostgresAttemptStore(AttemptStore):
    def __init__(
        self, directory, *, database, startup_seconds=300, lease_seconds=60, exit_seconds=60, finalize_seconds=600
    ):
        super().__init__(directory, database=database)
        self.startup_seconds = startup_seconds
        self.lease_seconds = lease_seconds
        self.exit_seconds = exit_seconds
        self.finalize_seconds = finalize_seconds

    @contextmanager
    def unit_of_work(self, *, read_only=False, **identity):
        with self.database.transaction(read_only=read_only, **identity):
            yield UnitOfWork(self.db)

    def attempt_detail(self, attempt_id):
        from .history import retired_attempt

        with self.lock:
            try:
                return self.get(attempt_id)
            except KeyError:
                historical = retired_attempt(self.db, attempt_id=attempt_id)
                if historical is None:
                    raise
                return historical

    def gpu_node_bindings(self, attempt_id):
        with self.lock:
            row = self.db.execute(
                "SELECT gpu_node_bindings FROM task_attempts WHERE attempt_id=%s", (attempt_id,),
            ).fetchone()
            if row is None:
                raise AttemptFenced("Missing GPU attempt membership")
            return row[0]

    def guard_attempt(self, attempt_id):
        return self.transaction(attempt_id=attempt_id)

    def references_input_bundle(self, subdirectory, *, unreclaimed_only=False):
        with self.unit_of_work(read_only=True):
            if self.db.execute(
                """SELECT 1 FROM tasks WHERE status='QUEUED'
                AND spec::jsonb #>> '{payload,input_subdirectory}'=%s LIMIT 1""", (subdirectory,)
            ).fetchone():
                return True
            return super().references_input_bundle(subdirectory, unreclaimed_only=unreclaimed_only)

    def claim_scheduler(self):
        with self.lock:
            if not self.db.execute("SELECT pg_try_advisory_lock(184923151, 2)").fetchone()[0]:
                raise AttemptConflict("The database already has an active scheduler")

    def awaiting_publication(self):
        with self.unit_of_work(read_only=True):
            return [
                row[0]
                for row in self.db.execute(
                    """SELECT a.attempt_id FROM tasks t JOIN remote_attempts a ON t.current_attempt_id=a.attempt_id
                JOIN result_candidates c ON (c.task_id,c.attempt_id)=(t.id,a.attempt_id)
                WHERE t.desired_state='RUN' AND a.cleanup_complete=1 AND (
                    a.state='succeeded' AND (t.status='FINALIZING' OR t.status='RECOVERY_REQUIRED'
                        AND t.stop_reason IN ('FINALIZE_DEADLINE','STOP_AFTER_COMPLETE'))
                    OR t.status='FAILED' AND a.state='failed' AND c.outcome='failed'
                        AND c.artifact_upload_id IS NOT NULL
                        AND NOT EXISTS (SELECT 1 FROM artifact_manifests m WHERE m.digest=c.manifest_digest)
                        AND EXISTS (SELECT 1 FROM artifact_uploads u WHERE u.id=c.artifact_upload_id AND u.state='SEALED'))
                ORDER BY t.updated_at,t.id"""
                )
            ]

    def stop_after_complete(self, attempt_id):
        with self.unit_of_work(read_only=True):
            return (
                self.db.execute(
                    """SELECT 1 FROM execution_intents WHERE attempt_id=%s
                AND operation='STOP_AFTER_COMPLETE' AND state NOT IN ('DONE','RETIRED')""",
                    (attempt_id,),
                ).fetchone()
                is not None
            )

    def pending_stops(self):
        with self.unit_of_work(read_only=True):
            return [
                row[0]
                for row in self.db.execute(
                    """SELECT a.attempt_id FROM tasks t JOIN remote_attempts a ON a.attempt_id=t.current_attempt_id
                WHERE t.status IN ('CANCELLING','RECOVERY_REQUIRED') AND t.desired_state='CANCEL' AND a.cancelled_at IS NULL
                ORDER BY t.updated_at,t.id"""
                )
            ]

    def expire_pod_observation(self, attempt_id, pod_uid):
        # Loss of contact expires a positive grant observation. A previously
        # rejected Pod keeps its known rejection until freshly verified.
        with self.unit_of_work(attempt_id=attempt_id):
            self.db.execute(
                """UPDATE observed_pods SET eligible_until=clock_timestamp()
                WHERE attempt_id=%s AND pod_uid=%s AND currently_eligible""",
                (attempt_id, pod_uid),
            )

    def invalidate_absent_pods(self, attempt_id, live_uids):
        with self.unit_of_work(attempt_id=attempt_id):
            self.db.execute(
                """UPDATE observed_pods SET currently_eligible=false,eligible_until=clock_timestamp()
                WHERE attempt_id=%s AND currently_eligible AND NOT (pod_uid=ANY(%s::text[]))""",
                (attempt_id, live_uids),
            )

    def verify_qualification(self, model_id, qualification_sha256, *, profile_sha256, image_digest):
        with self.transaction(proof=("model", model_id)):
            return super().verify_qualification(
                model_id, qualification_sha256, profile_sha256=profile_sha256, image_digest=image_digest
            )

    def verify_external_validation(self, model_id, deployment_id, proof_sha256, *, profile_sha256, image_digest):
        with self.transaction(proof=("external", model_id, deployment_id)):
            return super().verify_external_validation(
                model_id, deployment_id, proof_sha256, profile_sha256=profile_sha256, image_digest=image_digest
            )

    def task_detail(self, task_id, *, project):
        with self.unit_of_work(read_only=True) as work:
            self.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            task = work.tasks.get(task_id)
            if task["project_id"] != project:
                raise KeyError("Task does not exist")
            attempts = self.db.execute(
                """SELECT a.attempt_no,r.attempt_id,r.fencing_token,r.state,r.job_uid,r.pod_uid,
                r.cleanup_complete,r.objects_cleaned FROM task_attempts a JOIN remote_attempts r USING(attempt_id)
                WHERE a.task_id=%s ORDER BY attempt_no""",
                (task_id,),
            ).fetchall()
            detail = {**work.tasks.public(task), "attempts": attempts}
            if task["status"] == "QUEUED" and task["pool_id"] == "gpu":
                blocker = work.scheduler.pool_blocker(task)
                if blocker:
                    detail["dispatch_blocker"] = blocker
            if task["status"] == "FAILED" and task["current_attempt_id"]:
                diagnostic = self.failure_diagnostic(task["current_attempt_id"])
                if diagnostic:
                    detail["failure_diagnostic"] = diagnostic
            return detail

    def failure_diagnostic(self, attempt_id):
        from local_platform.cluster_execution.artifact_store.repository import artifact_ref

        with self.unit_of_work(read_only=True):
            row = self.db.execute(
                """SELECT c.attempt_id,c.manifest_digest,u.project_id,u.artifact_id,u.artifact_revision
                   FROM result_candidates c JOIN artifact_manifests m ON m.digest=c.manifest_digest
                   JOIN artifact_uploads u ON u.id=c.artifact_upload_id
                   WHERE c.attempt_id=%s AND c.outcome='failed' AND u.state='SEALED'
                     AND m.manifest->>'attempt_id'=c.attempt_id AND m.manifest->>'pod_uid'=c.pod_uid""",
                (attempt_id,),
            ).fetchone()
        if row:
            return {"attempt_id": attempt_id, "artifact_ref": artifact_ref(row["project_id"], row["artifact_id"], row["artifact_revision"]),
                    "manifest_sha256": row["manifest_digest"], "outcome": "failed"}

    def record_diagnostic(self, attempt_id, manifest, checksum):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["current_attempt_id"] != attempt_id or task["desired_state"] != "RUN" or task["status"] != "FAILED":
                raise AttemptFenced("Failure diagnostic belongs to a superseded or cancelled task")
            attempt = self.get(attempt_id)
            if not attempt["cleanup_complete"] or attempt["state"] != "failed" or attempt["cancelled_at"]:
                raise AttemptFenced("Failure diagnostic requires a reclaimed failed worker")
            candidate = self.db.execute(
                """SELECT c.attempt_id FROM result_candidates c JOIN artifact_uploads u ON u.id=c.artifact_upload_id
                   WHERE (c.task_id,c.attempt_id,c.attempt_fence,c.pod_uid,c.result_digest,c.manifest_digest)
                     =(%s,%s,%s,%s,%s,%s) AND c.outcome='failed' AND u.state='SEALED' FOR UPDATE OF u""",
                (task["id"], attempt_id, attempt["fencing_token"], attempt["pod_uid"], attempt["result_sha256"], checksum),
            ).fetchone()
            if not candidate:
                raise AttemptFenced("No authenticated failed object candidate matches the verified manifest")
            written = self.db.execute(
                """INSERT INTO artifact_manifests(digest,manifest,byte_count,file_count)
                   VALUES(%s,%s,%s,%s) ON CONFLICT(digest) DO NOTHING RETURNING digest""",
                (checksum, Jsonb(manifest), manifest["size_bytes"], len(manifest["files"])),
            ).fetchone()
            if written:
                revised = self.db.execute(
                    "UPDATE tasks SET updated_at=clock_timestamp() WHERE id=%s RETURNING *", (task["id"],)
                ).fetchone()
                work.tasks.event(revised, "FAILURE_DIAGNOSTIC_VERIFIED", {"attempt_id": attempt_id, "manifest_sha256": checksum})

    def task_events(self, task_id, *, project, cursor, limit):
        with self.unit_of_work(read_only=True) as work:
            if work.tasks.get(task_id)["project_id"] != project:
                raise KeyError("Task does not exist")
            rows = self.db.execute(
                """SELECT event_id,revision,event_type,payload,created_at FROM task_events
                   WHERE task_id=%s AND event_id>%s ORDER BY event_id LIMIT %s""", (task_id, cursor, limit)
            ).fetchall()
            return {"task_id": task_id, "events": rows, "cursor": rows[-1]["event_id"] if rows else cursor}

    def accept_task(self, scope, source_id, key, request):
        from local_platform.cluster_execution.models import identifier

        identifier(scope, "scope")
        identifier(source_id, "run")
        with self.unit_of_work() as work:
            return work.tasks.accept("default", "team", key, scope, source_id, request)

    def prepare_queued(self, namespace):
        try:
            with self.unit_of_work() as work:
                candidate = work.scheduler.next_task()
                if candidate is None:
                    return None
                task = self.db.execute(
                    "SELECT * FROM tasks WHERE id=%s AND status='QUEUED' FOR UPDATE SKIP LOCKED", (candidate["id"],)
                ).fetchone()
                if task is None or work.tasks.expire_queued(task):
                    return None
                return self._bind_queued(work, task, namespace)
        except ActivePoolFull:
            return None

    def _bind_queued(self, work, task, namespace):
        binding = work.scheduler.reserve_active(task)
        prior = self.db.execute("SELECT 1 FROM task_attempts WHERE task_id=%s LIMIT 1", (task["id"],)).fetchone()
        attempt = super().create(
            scope=task["scope"],
            run_id=execution_source(task),
            namespace=namespace,
            request=json.loads(task["spec"]),
            retry=bool(prior),
        )
        budget = attempt["envelope"].get("profile_snapshot", {}).get("budgets", {})
        work.tasks.bind(task["id"], attempt, startup_seconds=budget.get("startup_seconds", self.startup_seconds),
                        gpu_node_bindings=binding)
        work.intents.ensure(attempt, "CREATE_JOB")
        work.scheduler.charged(task)
        return self.get(attempt["attempt_id"])

    def create(self, *, scope, run_id, namespace, request, retry=False):
        digest = document_digest({"scope": scope, "run_id": run_id, **request})
        with self.unit_of_work(run=(scope, run_id)) as work:
            previous = self.latest_for_run(scope, run_id)
            if previous is None:
                from .history import retired_attempt

                historical = retired_attempt(self.db, scope=scope, run_id=run_id)
                if historical is not None:
                    if retry or historical["request_sha256"] != digest:
                        raise AttemptConflict("Imported execution is read-only; create a new qualified execution")
                    return historical
            task = self.db.execute(
                "SELECT * FROM tasks WHERE project_id='default' AND scope=%s AND source_id=%s FOR UPDATE",
                (scope, run_id),
            ).fetchone()
            if task is None:
                if previous is not None:
                    raise AttemptConflict("This execution identity belongs to another project")
                receipt = work.tasks.accept(
                    "default",
                    "team",
                    document_digest([scope, run_id]),
                    scope,
                    run_id,
                    request,
                    operation="cluster-invocation",
                )
                task = work.tasks.get(receipt["id"], lock=True)
            elif task["spec_digest"] != digest:
                raise AttemptConflict("Task already has a different frozen execution request")
            if previous is not None and task["status"] != "QUEUED":
                if not retry:
                    return previous
                task = work.tasks.requeue(task, previous)
            if task["status"] != "QUEUED" or task["desired_state"] != "RUN":
                raise AttemptFenced("Task is not authorized to launch an attempt")
            return self._bind_queued(work, task, namespace)

    @contextmanager
    def input_guard(self, attempt_id):
        # Session locks are reentrant, so reserve locally too. Never keep an
        # SQL transaction or the store mutex across Kubernetes requests.
        with super().input_guard(attempt_id) as local:
            if not local:
                yield False
                return
            with self.lock:
                acquired = self.db.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 4806))", (attempt_id,)
                ).fetchone()[0]
            try:
                yield acquired
            finally:
                if acquired:
                    with self.lock:
                        self.db.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 4806))", (attempt_id,))

    def _check_startup_deadline(self, task):
        if (
            task["startup_deadline_at"]
            and task["status"] == "STARTING"
            and self.db.execute(
                "SELECT clock_timestamp() >= %s::timestamptz", (task["startup_deadline_at"],)
            ).fetchone()[0]
        ):
            raise AttemptFenced("STARTUP_DEADLINE")

    def freeze_manifest(self, attempt_id, manifest):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            work.intents.authorize_creation(self.get(attempt_id), task)
            self._check_startup_deadline(task)
            super().freeze_manifest(attempt_id, manifest)

    def _job_unissued(self, row):
        return super()._job_unissued(row) and self.db.execute(
            """SELECT 1 FROM execution_intents WHERE attempt_id=%s AND operation='CREATE_JOB'
               AND target_kind='Job' AND target_name=%s AND spec_digest=%s
               AND state='PENDING' AND target_uid IS NULL AND issued_epoch IS NULL FOR UPDATE""",
            (row["attempt_id"], row["job_name"], row["request_sha256"]),
        ).fetchone() is not None

    def submission_started(self, attempt_id):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            attempt = self.get(attempt_id)
            task = work.tasks.for_attempt(attempt_id)
            self._check_startup_deadline(task)
            work.intents.create_issued(attempt, task)
            return super().submission_started(attempt_id)

    def bind_job(self, attempt_id, uid):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            attempt = super().bind_job(attempt_id, uid)
            work.intents.state(work.intents.ensure(attempt, "CREATE_JOB", uid=uid)["id"], "DONE")
            return attempt

    def uncertain_create(self, attempt_id, error):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            row = work.intents.ensure(self.get(attempt_id), "CREATE_JOB")
            if row["state"] == "ISSUED":
                work.intents.state(row["id"], "UNKNOWN", error=str(error))

    def authorize_delete(self, attempt_id, kind, name, uid):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            attempt = self.get(attempt_id)
            claim = kind == "Pod" and self.uses_input_claim(self.manifest(attempt_id))
            return work.intents.delete_issued(
                attempt, work.tasks.for_attempt(attempt_id), kind, name, uid, input_claim=claim
            )

    def acknowledge_delete(self, attempt_id, intent_id, *, error=None):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            work.intents.state(intent_id, "UNKNOWN" if error else "DONE", error=error)

    def mark_objects_cleaned(self, attempt_id):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            if not super().mark_objects_cleaned(attempt_id):
                return False
            work.intents.collected(self.get(attempt_id))
            return True

    def request_retry(self, task_id, **command):
        with self.unit_of_work() as work:
            target = work.tasks.get(task_id)
            with self.database.transaction(run=(target["scope"], execution_source(target))):
                return work.tasks.retry(task_id, **command)

    def enforce_deadlines(self, limit=64):
        with self.unit_of_work(read_only=True) as work:
            candidates = work.scheduler.expired(limit, self.exit_seconds)
        for candidate in candidates:
            with self.unit_of_work(run=(candidate["scope"], execution_source(candidate))) as work:
                task = work.tasks.get(candidate["id"], lock=True)
                if task["status"] == "QUEUED":
                    work.tasks.expire_queued(task)
                    continue
                deadline = work.scheduler.deadline(task["id"], self.exit_seconds)
                if not deadline or not deadline[0]:
                    continue
                reason = deadline[0]
                if reason == "STOP_UNCONFIRMED":
                    work.tasks.transition(task["id"], "RECOVERY_REQUIRED", reason)
                    continue
                if reason in {"FINALIZE_DEADLINE", "STOP_AFTER_COMPLETE"}:
                    if reason == "STOP_AFTER_COMPLETE":
                        attempt = self.get(task["current_attempt_id"])
                        work.intents.ensure(attempt, reason, uid=attempt["job_uid"])
                    row = self.db.execute(
                        """UPDATE tasks SET status='RECOVERY_REQUIRED',stop_reason=%s
                        WHERE id=%s RETURNING *""",
                        (reason, task["id"]),
                    ).fetchone()
                    work.tasks.event(row, reason, {"attempt_id": row["current_attempt_id"]})
                    continue
                work.tasks.cancel(
                    task["id"],
                    project=task["project_id"],
                    actor=task["actor_id"],
                    expected_revision=task["revision"],
                    key=task["current_attempt_id"],
                    operation="expire:" + reason,
                    reason=reason,
                )
                work.leases.stop(task["current_attempt_id"], "EXPIRED" if reason == "LEASE_EXPIRED" else "REVOKED")
                self._cancel_attempt(work, task["current_attempt_id"])

    def observe_pod(self, attempt_id, pod, *, eligible=False):
        with self.unit_of_work(attempt_id=attempt_id):
            attempt = self.get(attempt_id)
            metadata = pod["metadata"]
            job_uid = attempt["job_uid"]
            if not job_uid or not any(
                owner.get("kind") == "Job" and owner.get("controller") is True and owner.get("uid") == job_uid
                for owner in metadata.get("ownerReferences", [])
            ):
                raise AttemptFenced("Observed Pod has no matching Job owner")
            terminal = super().observe_pod(attempt_id, pod)
            spec = pod.get("spec", {})
            pod_uid = metadata["uid"]
            self.db.execute(
                """INSERT INTO observed_pods(attempt_id,pod_uid,job_uid,node_name,spec_digest,eligible,currently_eligible,eligible_until)
                VALUES(%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s))
                ON CONFLICT(attempt_id,pod_uid) DO UPDATE SET node_name=excluded.node_name,
                spec_digest=excluded.spec_digest,eligible=observed_pods.eligible OR excluded.eligible,
                currently_eligible=excluded.currently_eligible,eligible_until=excluded.eligible_until,
                verified_at=clock_timestamp()""",
                (
                    attempt_id,
                    pod_uid,
                    job_uid,
                    spec.get("nodeName"),
                    document_digest(spec),
                    eligible and not terminal,
                    eligible and not terminal,
                    self.lease_seconds,
                ),
            )
            if terminal:
                status = pod["status"]
                evidence = {
                    "source": "kubernetes_pod_status",
                    "job_uid": job_uid,
                    "pod_uid": pod_uid,
                    "node_name": spec.get("nodeName"),
                    "phase": status["phase"],
                }
                groups = ["initContainerStatuses", "containerStatuses"]
                if status.get("ephemeralContainerStatuses"):
                    groups.append("ephemeralContainerStatuses")
                for group in groups:
                    evidence[group] = [
                        {
                            "name": c.get("name"),
                            "exit": c.get("state", {}).get("terminated", {}).get("exitCode"),
                            "reason": c.get("state", {}).get("terminated", {}).get("reason"),
                        }
                        for c in status.get(group, [])
                    ]
                self.db.execute(
                    """INSERT INTO reclamation_evidence(attempt_id,pod_uid,evidence_digest,evidence)
                    VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (attempt_id, pod_uid, document_digest(evidence), Jsonb(evidence)),
                )
            return terminal

    def start_worker(self, attempt_id, *, fencing_token, pod_uid, token, evidence):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["current_attempt_id"] != attempt_id or task["desired_state"] != "RUN":
                raise AttemptFenced("Attempt is no longer authorized to start work")
            attempt = self.authenticate(attempt_id, fencing_token=fencing_token, token=token)
            if attempt["pod_uid"] not in {None, pod_uid}:
                raise PodAlreadyBound("ATTEMPT_FENCED")
            if attempt["state"] not in {"submitted", "running"}:
                raise AttemptFenced("Attempt is no longer authorized to grant this Pod")
            if attempt["pod_uid"] == pod_uid:
                replay = super().start_worker(
                    attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, evidence=evidence
                )
                work.leases.check(replay, hashlib.sha256(token.encode()).hexdigest())
                return {**replay, "worker_lease": work.leases.timing(attempt_id)}
            self._check_startup_deadline(task)
            if task["status"] == "RUNNING" and work.scheduler.deadline(task["id"])[0] == "RUN_DEADLINE":
                raise AttemptFenced("RUN_DEADLINE")
            observation = self.db.execute(
                """SELECT currently_eligible,node_name,eligible_until>clock_timestamp() AS fresh FROM observed_pods
                    WHERE attempt_id=%s AND pod_uid=%s
                    AND job_uid=(SELECT job_uid FROM remote_attempts WHERE attempt_id=%s)""",
                (attempt_id, pod_uid, attempt_id),
            ).fetchone()
            if observation and observation["node_name"] and not observation["currently_eligible"]:
                raise AttemptFenced("The orchestrator did not authorize this assigned Pod")
            if observation is None or not (observation["currently_eligible"] and observation["fresh"]):
                raise ObservationPending("POD_NOT_VERIFIED")
            attempt = super().start_worker(
                attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, evidence=evidence
            )
            work.leases.grant(attempt, hashlib.sha256(token.encode()).hexdigest(), seconds=self.lease_seconds)
            work.tasks.transition(
                task["id"], "RUNNING", "WORKER_GRANTED", run_seconds=attempt["envelope"]["deadline_seconds"]
            )
            return {**attempt, "worker_lease": work.leases.timing(attempt_id)}

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            attempt = super().heartbeat(
                attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, evidence=evidence
            )
            if attempt["cancel_requested"] or task["desired_state"] != "RUN":
                return {**attempt, "cancel_requested": True}
            if work.scheduler.deadline(task["id"])[0] == "RUN_DEADLINE":
                raise AttemptFenced("RUN_DEADLINE")
            work.leases.renew(attempt, hashlib.sha256(token.encode()).hexdigest(), seconds=self.lease_seconds)
            grant = {}
            warmup = attempt["envelope"]["payload"].get("invocation", {}).get("warmup")
            if warmup and "warmup" in (evidence or {}):
                from .evaluation_warmup import heartbeat
                grant = heartbeat(work, task, attempt, (evidence or {}).get("warmup", {}), warmup["idle_seconds"])
            return {**attempt, "worker_lease": work.leases.timing(attempt_id), **grant}

    def publish(self, attempt_id, *, fencing_token, pod_uid, token, result):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["desired_state"] != "RUN" or task["current_attempt_id"] != attempt_id:
                raise AttemptFenced("Cancelled or superseded attempt cannot publish a late result")
            previous = self.get(attempt_id)
            attempt = super().publish(
                attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, result=result
            )
            if previous["result_sha256"] is None:
                if work.scheduler.deadline(task["id"])[0] == "RUN_DEADLINE":
                    raise AttemptFenced("RUN_DEADLINE")
                work.leases.check(attempt, hashlib.sha256(token.encode()).hexdigest())
                task = work.tasks.transition(
                    task["id"], "FINALIZING", "CANDIDATE_ACCEPTED",
                    finalize_seconds=attempt["envelope"].get("profile_snapshot", {}).get("budgets", {}).get("finalize_seconds", self.finalize_seconds)
                )
                work.publications.candidate(task, attempt, exit_seconds=self.exit_seconds)
                work.leases.stop(attempt_id, "FINISHED")
            receipt = self.db.execute(
                """SELECT attempt_id,task_id,pod_uid,attempt_fence,result_digest,manifest_digest,receipt_revision,exit_deadline_at
                FROM result_candidates WHERE attempt_id=%s""",
                (attempt_id,),
            ).fetchone()
            return {**attempt, "candidate_receipt": receipt}

    def request_cancel(self, task_id, *, project, actor, key, expected_revision, orchestrated_stop=False):
        with self.unit_of_work() as work:
            target = work.tasks.get(task_id)
            # Order all cross-repository mutations by source and then task/attempt.
            with self.database.transaction(run=(target["scope"], execution_source(target))):
                def stop_attempt(attempt_id):
                    if orchestrated_stop:
                        work.leases.stop(attempt_id, "REVOKED")
                    else:
                        self._cancel_attempt(work, attempt_id)

                receipt, _ = work.tasks.cancel(
                    task_id, project=project, actor=actor, key=key, expected_revision=expected_revision,
                    stop_attempt=stop_attempt,
                )
                return receipt

    def cancel(self, attempt_id):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["current_attempt_id"] != attempt_id:
                raise AttemptFenced("Cancellation refers to a superseded attempt")
            if task["status"] == "SUCCEEDED":
                return self.get(attempt_id)
            if task["desired_state"] != "CANCEL":
                work.tasks.cancel(
                    task["id"],
                    expected_revision=task["revision"],
                    project=task["project_id"],
                    actor=task["actor_id"],
                    key=attempt_id,
                    operation="cluster-invocation:cancel",
                )
            return self._cancel_attempt(work, attempt_id)

    def _cancel_attempt(self, work, attempt_id):
        task = work.tasks.for_attempt(attempt_id)
        if task["current_attempt_id"] != attempt_id:
            raise AttemptFenced("Cancellation refers to a superseded attempt")
        attempt = super().cancel(attempt_id)
        if task["desired_state"] != "CANCEL":
            return attempt
        if not attempt["cancelled_at"]:
            # The v1 worker can already have registered a candidate. Its result
            # stays immutable while the cancellation fences formal publication.
            self.db.execute(
                """UPDATE remote_attempts SET cancelled_at=clock_timestamp(),
                state=CASE WHEN cleanup_complete=1 THEN 'cancelled' ELSE 'cancelling' END WHERE attempt_id=%s""",
                (attempt_id,),
            )
            attempt = self.get(attempt_id)
        work.leases.stop(attempt_id, "REVOKED")
        if attempt["cleanup_complete"]:
            self._record_reclaimed(work, task, attempt)
        return attempt

    def mark_reclaimed(self, attempt_id, *, failed_reason=None):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if self.db.execute(
                """SELECT 1 FROM remote_pods p WHERE attempt_id=%s AND NOT EXISTS
                    (SELECT 1 FROM reclamation_evidence e WHERE e.attempt_id=p.attempt_id AND e.pod_uid=p.uid) LIMIT 1""",
                (attempt_id,),
            ).fetchone():
                raise AttemptConflict("A remote Pod lacks confirmed termination evidence")
            attempt = super().mark_reclaimed(attempt_id, failed_reason=failed_reason)
            self._record_reclaimed(work, task, attempt)
            return attempt

    def _record_reclaimed(self, work, task, attempt):
        work.intents.reclaimed(attempt)
        self.db.execute("UPDATE task_attempts SET reclaimed=true WHERE attempt_id=%s", (attempt["attempt_id"],))
        if task["current_attempt_id"] != attempt["attempt_id"]:
            return
        if task["desired_state"] == "CANCEL":
            state = (
                "EXPIRED"
                if task["stop_reason"] in {"RUN_DEADLINE", "STARTUP_DEADLINE"}
                else ("FAILED" if task["stop_reason"] == "LEASE_EXPIRED" else "CANCELLED")
            )
            work.tasks.transition(task["id"], state, "WORKER_RECLAIMED")
        elif (
            attempt["state"] == "succeeded"
            and task["status"] == "RECOVERY_REQUIRED"
            and task["stop_reason"] == "STOP_AFTER_COMPLETE"
        ):
            work.tasks.transition(task["id"], "FINALIZING", "WORKER_RECLAIMED")
        elif attempt["state"] != "succeeded":
            work.tasks.transition(task["id"], "FAILED", "WORKER_RECLAIMED")
        work.leases.stop(attempt["attempt_id"], "RELEASED")

    def commit_verified_output(self, attempt_id, manifest, checksum):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            return work.publications.commit(task, self.get(attempt_id), manifest, checksum)
