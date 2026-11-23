"""Enlist the existing cluster invocation, callback and sealed-output paths in PostgreSQL."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json

from psycopg.types.json import Jsonb

from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced, ObservationPending, PodAlreadyBound, document_digest
from local_platform.cluster_execution.store import AttemptStore
from .task_repository import UnitOfWork


class PostgresAttemptStore(AttemptStore):
    def __init__(self, directory, *, database, startup_seconds=300, lease_seconds=60, finalize_seconds=600):
        super().__init__(directory, database=database)
        self.startup_seconds = startup_seconds
        self.lease_seconds = lease_seconds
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

    def guard_attempt(self, attempt_id):
        return self.transaction(attempt_id=attempt_id)

    def claim_scheduler(self):
        with self.lock:
            if not self.db.execute("SELECT pg_try_advisory_lock(184923151, 2)").fetchone()[0]:
                raise AttemptConflict("The database already has an active scheduler")

    def awaiting_publication(self):
        with self.unit_of_work(read_only=True):
            return [row[0] for row in self.db.execute(
                """SELECT a.attempt_id FROM tasks t JOIN remote_attempts a ON t.current_attempt_id=a.attempt_id
                WHERE t.status='FINALIZING' AND t.desired_state='RUN' AND a.cleanup_complete=1
                AND a.state='succeeded' ORDER BY t.updated_at,t.id""")]

    def pending_stops(self):
        with self.unit_of_work(read_only=True):
            return [row[0] for row in self.db.execute(
                """SELECT a.attempt_id FROM tasks t JOIN remote_attempts a ON a.attempt_id=t.current_attempt_id
                WHERE t.status='CANCELLING' AND t.desired_state='CANCEL' AND a.cancelled_at IS NULL
                ORDER BY t.updated_at,t.id""")]

    def invalidate_absent_pods(self, attempt_id, live_uids):
        with self.unit_of_work(attempt_id=attempt_id):
            self.db.execute(
                """UPDATE observed_pods SET currently_eligible=false,eligible_until=clock_timestamp()
                WHERE attempt_id=%s AND currently_eligible AND NOT (pod_uid=ANY(%s::text[]))""", (attempt_id, live_uids))

    def verify_qualification(self, model_id, qualification_sha256, *, profile_sha256, image_digest):
        with self.transaction(proof=("model", model_id)):
            return super().verify_qualification(
                model_id, qualification_sha256, profile_sha256=profile_sha256, image_digest=image_digest
            )

    def verify_external_validation(
        self, model_id, deployment_id, proof_sha256, *, profile_sha256, image_digest
    ):
        with self.transaction(proof=("external", model_id, deployment_id)):
            return super().verify_external_validation(
                model_id, deployment_id, proof_sha256, profile_sha256=profile_sha256, image_digest=image_digest
            )

    def task_detail(self, task_id, *, project):
        with self.unit_of_work() as work:
            task = work.tasks.get(task_id, lock=True)
            if task["project_id"] != project:
                raise KeyError("Task does not exist")
            attempts = self.db.execute(
                """SELECT a.attempt_no,r.attempt_id,r.fencing_token,r.state,r.job_uid,r.pod_uid,
                r.cleanup_complete,r.objects_cleaned FROM task_attempts a JOIN remote_attempts r USING(attempt_id)
                WHERE a.task_id=%s ORDER BY attempt_no""",
                (task_id,),
            ).fetchall()
            return {**work.tasks.public(task), "attempts": attempts}

    def accept_task(self, scope, source_id, key, request):
        from local_platform.cluster_execution.models import identifier

        identifier(scope, "scope")
        identifier(source_id, "run")
        with self.unit_of_work() as work:
            return work.tasks.accept("default", "team", key, scope, source_id, request)

    def prepare_queued(self, namespace):
        with self.unit_of_work() as work:
            next_task = self.db.execute("""SELECT id,scope,source_id FROM tasks
                WHERE project_id='default' AND status='QUEUED' ORDER BY priority DESC,created_at,id LIMIT 1""").fetchone()
            if next_task is None:
                return None
            with self.database.transaction(run=(next_task["scope"], next_task["source_id"])):
                task = work.tasks.get(next_task["id"], lock=True)
                if task["status"] != "QUEUED":
                    return None
                if work.tasks.expire_queued(task):
                    return None
                return self.create(
                    scope=task["scope"],
                    run_id=task["source_id"],
                    namespace=namespace,
                    request=json.loads(task["spec"]),
                )

    def create(self, *, scope, run_id, namespace, request, retry=False):
        with self.unit_of_work(run=(scope, run_id)) as work:
            key = document_digest([scope, run_id])
            previous = self.latest_for_run(scope, run_id)
            if previous is None:
                from .history import retired_attempt
                historical = retired_attempt(self.db, scope=scope, run_id=run_id)
                if historical is not None:
                    if retry or historical["request_sha256"] != document_digest({"scope":scope,"run_id":run_id,**request}):
                        raise AttemptConflict("Imported execution is read-only; create a new qualified execution")
                    return historical
            if previous is not None and not retry:
                if previous["request_sha256"] != document_digest({"scope": scope, "run_id": run_id, **request}):
                    raise AttemptConflict("Task already has a different frozen execution request")
                return previous
            task = self.db.execute(
                """SELECT * FROM tasks WHERE project_id='default' AND scope=%s AND source_id=%s
                FOR UPDATE""",
                (scope, run_id),
            ).fetchone()
            if task is None:
                accepted = work.tasks.accept(
                    "default", "team", key, scope, run_id, request, operation="cluster-invocation"
                )
                task = work.tasks.get(accepted["id"], lock=True)
            elif task["spec_digest"] != document_digest({"scope": scope, "run_id": run_id, **request}):
                raise AttemptConflict("Task already has a different frozen execution request")
            if previous is not None:
                task = work.tasks.requeue(task, previous)
            attempt = super().create(
                scope=scope, run_id=run_id, namespace=namespace, request=request, retry=retry
            )
            work.tasks.bind(task["id"], attempt, startup_seconds=self.startup_seconds)
            return self.get(attempt["attempt_id"])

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
                (attempt_id, pod_uid, job_uid, spec.get("nodeName"), document_digest(spec),
                 eligible and not terminal, eligible and not terminal, self.lease_seconds),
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
                for group in ("initContainerStatuses", "containerStatuses"):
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
                replay = super().start_worker(attempt_id, fencing_token=fencing_token, pod_uid=pod_uid,
                                              token=token, evidence=evidence)
                work.leases.check(replay, hashlib.sha256(token.encode()).hexdigest())
                return {**replay, "worker_lease":work.leases.timing(attempt_id)}
            if task["startup_deadline_at"] and task["status"] == "STARTING" and self.db.execute(
                "SELECT clock_timestamp() >= %s::timestamptz", (task["startup_deadline_at"],)
            ).fetchone()[0]:
                raise AttemptFenced("STARTUP_DEADLINE")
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
            return {**attempt, "worker_lease":work.leases.timing(attempt_id)}

    def heartbeat(self, attempt_id, *, fencing_token, pod_uid, token, evidence=None):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            attempt = super().heartbeat(
                attempt_id, fencing_token=fencing_token, pod_uid=pod_uid, token=token, evidence=evidence
            )
            if attempt["cancel_requested"] or task["desired_state"] != "RUN":
                return {**attempt, "cancel_requested": True}
            work.leases.renew(attempt, hashlib.sha256(token.encode()).hexdigest(), seconds=self.lease_seconds)
            return {**attempt, "worker_lease":work.leases.timing(attempt_id)}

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
                work.leases.check(attempt, hashlib.sha256(token.encode()).hexdigest())
                task = work.tasks.transition(
                    task["id"], "FINALIZING", "CANDIDATE_ACCEPTED", finalize_seconds=self.finalize_seconds
                )
                work.publications.candidate(task, attempt)
                work.leases.stop(attempt_id, "RELEASED")
            receipt = self.db.execute(
                """SELECT attempt_id,task_id,pod_uid,attempt_fence,result_digest,manifest_digest,receipt_revision
                FROM result_candidates WHERE attempt_id=%s""", (attempt_id,)
            ).fetchone()
            return {**attempt, "candidate_receipt":receipt}

    def request_cancel(self, task_id, *, project, actor, key, expected_revision, orchestrated_stop=False):
        with self.unit_of_work() as work:
            target = work.tasks.get(task_id)
            # Order all cross-repository mutations by source and then task/attempt.
            with self.database.transaction(run=(target["scope"], target["source_id"])):
                receipt, changed = work.tasks.cancel(
                    task_id, project=project, actor=actor, key=key, expected_revision=expected_revision
                )
                if changed and receipt["current_attempt_id"]:
                    if orchestrated_stop:
                        work.leases.stop(receipt["current_attempt_id"], "REVOKED")
                    else:
                        self._cancel_attempt(work, receipt["current_attempt_id"])
                return receipt

    def cancel(self, attempt_id):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            if task["current_attempt_id"] != attempt_id:
                raise AttemptFenced("Cancellation refers to a superseded attempt")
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
        self.db.execute("UPDATE task_attempts SET reclaimed=true WHERE attempt_id=%s", (attempt["attempt_id"],))
        if task["current_attempt_id"] != attempt["attempt_id"]:
            return
        if task["desired_state"] == "CANCEL":
            state = "EXPIRED" if task["stop_reason"] in {"RUN_DEADLINE", "STARTUP_DEADLINE"} else "CANCELLED"
            work.tasks.transition(task["id"], state, "WORKER_RECLAIMED")
        elif attempt["state"] != "succeeded":
            work.tasks.transition(task["id"], "FAILED", "WORKER_RECLAIMED")
        work.leases.stop(attempt["attempt_id"], "RELEASED")

    def commit_verified_output(self, attempt_id, manifest, checksum):
        with self.unit_of_work(attempt_id=attempt_id) as work:
            task = work.tasks.for_attempt(attempt_id)
            return work.publications.commit(task, self.get(attempt_id), manifest, checksum)
