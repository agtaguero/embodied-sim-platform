"""Durable authority and acknowledgement for Kubernetes side effects."""

from local_platform.cluster_execution.models import AttemptConflict, AttemptFenced


class IntentRepository:
    def __init__(self, db):
        self.db = db

    def ensure(self, attempt, operation, kind="Job", name=None, uid=None):
        name = name or attempt["job_name"]
        self.db.execute(
            """INSERT INTO execution_intents(attempt_id,operation,target_kind,target_name,target_uid,spec_digest)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(attempt_id,operation,target_kind,target_name) DO NOTHING""",
            (attempt["attempt_id"], operation, kind, name, uid, attempt["request_sha256"]),
        )
        row = self.db.execute(
            """SELECT * FROM execution_intents WHERE attempt_id=%s AND operation=%s AND target_kind=%s
                                AND target_name=%s FOR UPDATE""",
            (attempt["attempt_id"], operation, kind, name),
        ).fetchone()
        if row["spec_digest"] != attempt["request_sha256"] or uid and row["target_uid"] not in (None, uid):
            raise AttemptFenced("An execution intent identifies a different immutable object")
        if uid and row["target_uid"] is None:
            self.db.execute("UPDATE execution_intents SET target_uid=%s WHERE id=%s", (uid, row["id"]))
        return row

    def state(self, identifier, state, *, error=None):
        self.db.execute(
            """UPDATE execution_intents SET state=%s,last_error=%s,updated_at=clock_timestamp(),
                 issued_epoch=CASE WHEN %s='ISSUED' THEN
                    nullif(current_setting('sim_platform.controller_epoch',true),'')::bigint ELSE issued_epoch END
                           WHERE id=%s AND state NOT IN ('DONE','RETIRED')""",
            (state, error, state, identifier),
        )

    def authorize_creation(self, attempt, task):
        row = self.ensure(attempt, "CREATE_JOB")
        if (
            task["desired_state"] != "RUN"
            or task["current_attempt_id"] != attempt["attempt_id"]
            or row["state"] == "RETIRED"
        ):
            raise AttemptFenced("The task no longer authorizes creation of this attempt")
        return row

    def create_issued(self, attempt, task):
        row = self.authorize_creation(attempt, task)
        self.state(row["id"], "ISSUED")

    def _terminated_input_owner(self, attempt, task, name, uid):
        # The Pod owns its generic ephemeral PVC. Its deletion must precede volume reclamation.
        # An init failure can leave no bound worker, but still needs an exact recorded Pod exit.
        if (task["current_attempt_id"] != attempt["attempt_id"] or task["desired_state"] != "RUN"
                or not attempt["job_uid"] or attempt["pod_uid"] not in (None, uid)):
            return False
        return self.db.execute(
            """SELECT 1 FROM remote_pods p
               JOIN observed_pods o ON o.attempt_id=p.attempt_id AND o.pod_uid=p.uid
               JOIN reclamation_evidence e ON e.attempt_id=p.attempt_id AND e.pod_uid=p.uid
               WHERE p.attempt_id=%s AND p.name=%s AND p.uid=%s AND p.terminal=1
                 AND o.job_uid=%s AND NOT o.currently_eligible
                 AND e.evidence->>'source'='kubernetes_pod_status'
                 AND e.evidence->>'job_uid'=o.job_uid AND e.evidence->>'pod_uid'=p.uid
                 AND e.evidence->>'phase'=p.phase LIMIT 1""",
            (attempt["attempt_id"], name, uid, attempt["job_uid"]),
        ).fetchone() is not None

    def delete_issued(self, attempt, task, kind, name, uid, *, input_claim=False):
        if not uid:
            raise AttemptFenced("An exact object UID is required before deletion")
        cancelled = task["desired_state"] == "CANCEL" and task["current_attempt_id"] == attempt["attempt_id"]
        duplicate = (
            kind == "Pod"
            and attempt["pod_uid"]
            and uid != attempt["pod_uid"]
            and self.db.execute(
                "SELECT 1 FROM observed_pods WHERE attempt_id=%s AND pod_uid=%s AND job_uid=%s",
                (attempt["attempt_id"], uid, attempt["job_uid"]),
            ).fetchone()
        )
        finished = (
            kind == "Job"
            and self.db.execute(
                """SELECT 1 FROM execution_intents WHERE attempt_id=%s
            AND operation='STOP_AFTER_COMPLETE' AND target_uid=%s AND state NOT IN ('DONE','RETIRED')""",
                (attempt["attempt_id"], uid),
            ).fetchone()
        )
        if not (attempt["cleanup_complete"] or cancelled or duplicate or finished):
            if kind != "Pod" or not input_claim or not self._terminated_input_owner(attempt, task, name, uid):
                raise AttemptFenced("Neither verified reclamation nor a persisted stop authorizes this deletion")
        if kind == "Job" and uid != attempt["job_uid"]:
            raise AttemptFenced("The Job UID differs from the ledger")
        if cancelled:
            self.ensure(attempt, "STOP_ATTEMPT", uid=attempt["job_uid"])
        if attempt["cleanup_complete"]:
            self.ensure(attempt, "GC_OBJECTS", uid=attempt["job_uid"])
        row = self.ensure(attempt, "DELETE_OBJECT", kind, name, uid)
        self.state(row["id"], "ISSUED")
        return row["id"]

    def reclaimed(self, attempt):
        job = self.ensure(attempt, "CREATE_JOB", uid=attempt["job_uid"])
        if not attempt["submitted_at"]:
            self.state(job["id"], "RETIRED")
        if attempt["cancelled_at"]:
            self.state(self.ensure(attempt, "STOP_ATTEMPT", uid=attempt["job_uid"])["id"], "DONE")
        self.db.execute(
            "UPDATE execution_intents SET state='DONE',updated_at=clock_timestamp() WHERE attempt_id=%s AND operation='STOP_AFTER_COMPLETE' AND state!='DONE'",
            (attempt["attempt_id"],),
        )
        gc = self.ensure(attempt, "GC_OBJECTS", uid=attempt["job_uid"])
        if attempt["objects_cleaned"]:
            self.state(gc["id"], "DONE")

    def collected(self, attempt):
        if not attempt["cleanup_complete"]:
            raise AttemptConflict("Object GC must follow confirmed worker reclamation")
        self.state(self.ensure(attempt, "GC_OBJECTS", uid=attempt["job_uid"])["id"], "DONE")
        # Successful collection includes a read-back for each private named input. A lost
        # DELETE response followed by a missing object settles that exact recorded intent.
        self.db.execute(
            """UPDATE execution_intents SET state='DONE',updated_at=clock_timestamp(),last_error=NULL
            WHERE attempt_id=%s AND operation='DELETE_OBJECT' AND state IN ('UNKNOWN','ISSUED')""",
            (attempt["attempt_id"],),
        )
