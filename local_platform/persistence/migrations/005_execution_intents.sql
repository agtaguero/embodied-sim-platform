-- A database commit authorizes each external operation before a controller touches Kubernetes.
CREATE TABLE execution_intents (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    attempt_id text NOT NULL REFERENCES remote_attempts(attempt_id),
    operation text NOT NULL CHECK (operation IN ('CREATE_JOB','STOP_ATTEMPT','STOP_AFTER_COMPLETE','GC_OBJECTS','DELETE_OBJECT')),
    target_kind text NOT NULL,
    target_name text NOT NULL,
    target_uid text,
    spec_digest text NOT NULL CHECK (spec_digest ~ '^[0-9a-f]{64}$'),
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','ISSUED','UNKNOWN','DONE','RETIRED')),
    issued_epoch bigint,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(attempt_id,operation,target_kind,target_name)
);
CREATE INDEX outstanding_execution_intents ON execution_intents(attempt_id,operation) WHERE state NOT IN ('DONE','RETIRED');

-- Upgrade the exact identities that already exist, including ambiguous CREATEs whose response was lost.
INSERT INTO execution_intents(attempt_id,operation,target_kind,target_name,target_uid,spec_digest,state)
SELECT attempt_id,'CREATE_JOB','Job',job_name,job_uid,request_sha256,
    CASE WHEN job_uid IS NOT NULL THEN 'DONE' WHEN submitted_at IS NOT NULL THEN 'UNKNOWN'
         WHEN cleanup_complete=1 THEN 'RETIRED' ELSE 'PENDING' END
FROM remote_attempts;
INSERT INTO execution_intents(attempt_id,operation,target_kind,target_name,target_uid,spec_digest,state)
SELECT a.attempt_id,'STOP_ATTEMPT','Job',a.job_name,a.job_uid,a.request_sha256,
       CASE WHEN a.cleanup_complete=1 THEN 'DONE' ELSE 'PENDING' END
FROM remote_attempts a JOIN tasks t ON t.current_attempt_id=a.attempt_id
WHERE t.desired_state='CANCEL' OR a.cancelled_at IS NOT NULL;
INSERT INTO execution_intents(attempt_id,operation,target_kind,target_name,target_uid,spec_digest,state)
SELECT attempt_id,'GC_OBJECTS','Job',job_name,job_uid,request_sha256,
       CASE WHEN objects_cleaned=1 THEN 'DONE' ELSE 'PENDING' END
FROM remote_attempts WHERE cleanup_complete=1;

CREATE FUNCTION persist_stop_intent() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    INSERT INTO execution_intents(attempt_id,operation,target_kind,target_name,target_uid,spec_digest,state)
    SELECT attempt_id,'STOP_ATTEMPT','Job',job_name,job_uid,request_sha256,
           CASE WHEN cleanup_complete=1 THEN 'DONE' ELSE 'PENDING' END
    FROM remote_attempts WHERE attempt_id=NEW.current_attempt_id
    ON CONFLICT(attempt_id,operation,target_kind,target_name) DO NOTHING;
    RETURN NEW;
END $$;
CREATE TRIGGER stop_intent AFTER UPDATE OF desired_state ON tasks FOR EACH ROW
WHEN (NEW.desired_state='CANCEL' AND OLD.desired_state='RUN' AND NEW.current_attempt_id IS NOT NULL)
EXECUTE FUNCTION persist_stop_intent();

CREATE TABLE execution_pools (
    id text PRIMARY KEY,
    active_capacity integer NOT NULL CHECK(active_capacity >= 0)
);
-- Installation policy for admitted attempts. Kubernetes allocates resources independently.
INSERT INTO execution_pools VALUES ('cpu',16),('gpu',8);
ALTER TABLE queue_limits ADD COLUMN weight integer NOT NULL DEFAULT 1 CHECK(weight BETWEEN 1 AND 1000);
ALTER TABLE queue_limits ADD COLUMN service_index numeric NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN enqueued_at timestamptz;
ALTER TABLE tasks ALTER COLUMN enqueued_at SET DEFAULT clock_timestamp();
-- Preserve revisions and the original clock of tasks accepted by prior schema versions.
CREATE UNIQUE INDEX task_execution_source ON tasks(scope,(CASE WHEN project_id='default' THEN source_id ELSE 'project-task-' || id::text END));
INSERT INTO remote_runs(scope,run_id)
SELECT scope, CASE WHEN project_id='default' THEN source_id ELSE 'project-task-' || id::text END FROM tasks
ON CONFLICT(scope,run_id) DO NOTHING;
CREATE INDEX IF NOT EXISTS expired_active_worker_lease ON worker_leases(expires_at) WHERE state='ACTIVE';

-- An idle project starts at the current service frontier; it cannot accumulate unlimited credit.
CREATE FUNCTION resume_project_turns() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.service_index := greatest(NEW.service_index, (SELECT min(service_index) FROM sim_platform.queue_limits
                                          WHERE category='project' AND queued>0));
    RETURN NEW;
END $$;
CREATE TRIGGER resume_project_turns BEFORE UPDATE OF queued ON queue_limits FOR EACH ROW
WHEN (NEW.category='project' AND OLD.queued=0 AND NEW.queued>0) EXECUTE FUNCTION resume_project_turns();

-- The API can clear a terminal pointer via this command, but cannot assign a worker or bind an attempt.
CREATE FUNCTION requeue_terminal_task(task uuid, expected bigint, seconds integer) RETURNS SETOF tasks
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    UPDATE tasks SET desired_state='RUN',status='QUEUED',stop_reason=NULL,current_attempt_id=NULL,
        enqueued_at=clock_timestamp(),queue_deadline_at=clock_timestamp()+make_interval(secs=>seconds),
        startup_deadline_at=NULL,run_deadline_at=NULL,finalize_deadline_at=NULL
    WHERE id=task AND revision=expected AND seconds>0 AND status IN ('FAILED','CANCELLED','EXPIRED')
        AND NOT EXISTS (SELECT 1 FROM task_attempts WHERE task_id=task AND NOT reclaimed)
        AND NOT EXISTS (SELECT 1 FROM publications WHERE task_id=task)
    RETURNING *;
$$;
REVOKE ALL ON FUNCTION requeue_terminal_task(uuid,bigint,integer) FROM PUBLIC;

ALTER TABLE worker_leases DROP CONSTRAINT worker_leases_state_check;
ALTER TABLE worker_leases ADD CHECK (state IN ('ACTIVE','FINISHED','RELEASED','REVOKED','EXPIRED'));
ALTER TABLE result_candidates ADD COLUMN exit_deadline_at timestamptz;
UPDATE result_candidates SET exit_deadline_at=accepted_at+interval '60 seconds';
ALTER TABLE result_candidates ALTER COLUMN exit_deadline_at SET NOT NULL;
UPDATE worker_leases l SET state='FINISHED' WHERE l.state='RELEASED' AND EXISTS
    (SELECT 1 FROM result_candidates c WHERE c.attempt_id=l.attempt_id);
CREATE INDEX candidate_exit_deadline ON result_candidates(exit_deadline_at);
