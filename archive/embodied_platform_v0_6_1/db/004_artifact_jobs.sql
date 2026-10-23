-- Reference migration for validation/import work, separate from physics attempts.
-- Apply after 001,002,003. Not executed against PostgreSQL in this delivery.
BEGIN;

-- Replace the old function on already-created databases as well as new installs.
CREATE OR REPLACE FUNCTION protect_release() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (OLD.status='PUBLISHED' AND NEW.status='DRAFT') OR
    (OLD.status='RETIRED' AND NEW.status<>'RETIRED') THEN
  RAISE EXCEPTION 'published catalog release cannot return to draft or be reactivated';
 END IF;
 IF OLD.status IN ('PUBLISHED','RETIRED') AND
    (NEW.payload IS DISTINCT FROM OLD.payload OR
     NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR
     NEW.release_id IS DISTINCT FROM OLD.release_id OR
     NEW.kind IS DISTINCT FROM OLD.kind OR
     NEW.contract_version IS DISTINCT FROM OLD.contract_version OR
     NEW.is_mock IS DISTINCT FROM OLD.is_mock) THEN
  RAISE EXCEPTION 'immutable published catalog release';
 END IF;
 RETURN NEW;
END $$;

CREATE TABLE artifact_jobs (
 work_id text PRIMARY KEY,
 project_id text NOT NULL REFERENCES projects,
 mode text NOT NULL CHECK(mode IN ('MODEL_VALIDATION','DATASET_IMPORT')),
 state text NOT NULL CHECK(state IN ('QUEUED','RUNNING','FINALIZING','SUCCEEDED','REJECTED','FAILED','CANCEL_REQUESTED','CANCELLED')),
 model_id text, dataset_id text,
 input_snapshot jsonb NOT NULL,
 input_snapshot_sha256 char(64) NOT NULL,
 max_attempts integer NOT NULL DEFAULT 3 CHECK(max_attempts>0),
 hard_deadline timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(project_id,work_id),
 FOREIGN KEY(project_id,model_id) REFERENCES models(project_id,model_id),
 FOREIGN KEY(project_id,dataset_id) REFERENCES datasets(project_id,dataset_id),
 CHECK((mode='MODEL_VALIDATION' AND model_id IS NOT NULL AND dataset_id IS NULL) OR
       (mode='DATASET_IMPORT' AND dataset_id IS NOT NULL AND model_id IS NULL)),
 CHECK(hard_deadline>created_at)
);

CREATE TABLE artifact_job_attempts (
 attempt_id text PRIMARY KEY,
 project_id text NOT NULL,
 work_id text NOT NULL,
 attempt_index integer NOT NULL CHECK(attempt_index>0),
 state text NOT NULL CHECK(state IN ('CREATED','RUNNING','ACCEPTED','REJECTED','INFRASTRUCTURE_FAILURE','CANCELLED')),
 instance_id text NOT NULL,
 lease_generation bigint NOT NULL CHECK(lease_generation>0),
 fence_token_hash char(64) NOT NULL,
 lease_expires_at timestamptz NOT NULL,
 frozen_spec_raw bytea NOT NULL,
 input_spec_sha256 char(64) NOT NULL,
 result_object_key text NOT NULL UNIQUE,
 report_artifact_id text,
 report_sha256 char(64),
 report_payload jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 UNIQUE(work_id,attempt_index),
 UNIQUE(project_id,work_id,attempt_id),
 FOREIGN KEY(project_id,work_id) REFERENCES artifact_jobs(project_id,work_id),
 FOREIGN KEY(project_id,report_artifact_id) REFERENCES artifacts(owner_project_id,artifact_id),
 CHECK(state NOT IN ('ACCEPTED','REJECTED') OR
       (report_artifact_id IS NOT NULL AND report_sha256 IS NOT NULL AND report_payload IS NOT NULL AND finished_at IS NOT NULL))
);

-- A logical work may have one active attempt. Lost work is marked failed before retry.
CREATE UNIQUE INDEX artifact_job_one_active_attempt ON artifact_job_attempts(work_id)
 WHERE state IN ('CREATED','RUNNING');
CREATE INDEX artifact_jobs_pending ON artifact_jobs(state,hard_deadline)
 WHERE state NOT IN ('SUCCEEDED','REJECTED','FAILED','CANCELLED');
CREATE INDEX artifact_job_attempts_expired ON artifact_job_attempts(lease_expires_at)
 WHERE state IN ('CREATED','RUNNING');

CREATE FUNCTION protect_artifact_job_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.work_id IS DISTINCT FROM OLD.work_id OR
    NEW.project_id IS DISTINCT FROM OLD.project_id OR
    NEW.mode IS DISTINCT FROM OLD.mode OR
    NEW.model_id IS DISTINCT FROM OLD.model_id OR
    NEW.dataset_id IS DISTINCT FROM OLD.dataset_id OR
    NEW.input_snapshot IS DISTINCT FROM OLD.input_snapshot OR
    NEW.input_snapshot_sha256 IS DISTINCT FROM OLD.input_snapshot_sha256 OR
    NEW.max_attempts IS DISTINCT FROM OLD.max_attempts OR
    NEW.hard_deadline IS DISTINCT FROM OLD.hard_deadline THEN
  RAISE EXCEPTION 'artifact work identity and inputs are immutable';
 END IF;
 IF OLD.state IN ('SUCCEEDED','REJECTED','FAILED','CANCELLED') AND NEW.state<>OLD.state THEN
  RAISE EXCEPTION 'terminal artifact work cannot be reopened';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_artifact_job BEFORE UPDATE ON artifact_jobs
 FOR EACH ROW EXECUTE FUNCTION protect_artifact_job_identity();

CREATE FUNCTION protect_artifact_attempt_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.attempt_id IS DISTINCT FROM OLD.attempt_id OR
    NEW.work_id IS DISTINCT FROM OLD.work_id OR
    NEW.project_id IS DISTINCT FROM OLD.project_id OR
    NEW.attempt_index IS DISTINCT FROM OLD.attempt_index OR
    NEW.instance_id IS DISTINCT FROM OLD.instance_id OR
    NEW.lease_generation IS DISTINCT FROM OLD.lease_generation OR
    NEW.fence_token_hash IS DISTINCT FROM OLD.fence_token_hash OR
    NEW.frozen_spec_raw IS DISTINCT FROM OLD.frozen_spec_raw OR
    NEW.input_spec_sha256 IS DISTINCT FROM OLD.input_spec_sha256 OR
    NEW.result_object_key IS DISTINCT FROM OLD.result_object_key THEN
  RAISE EXCEPTION 'artifact attempt identity is immutable; allocate a new attempt';
 END IF;
 IF OLD.state IN ('ACCEPTED','REJECTED','INFRASTRUCTURE_FAILURE','CANCELLED') AND
    (NEW.state IS DISTINCT FROM OLD.state OR
     NEW.report_artifact_id IS DISTINCT FROM OLD.report_artifact_id OR
     NEW.report_sha256 IS DISTINCT FROM OLD.report_sha256 OR
     NEW.report_payload IS DISTINCT FROM OLD.report_payload) THEN
  RAISE EXCEPTION 'terminal artifact attempt evidence is immutable';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_artifact_attempt BEFORE UPDATE ON artifact_job_attempts
 FOR EACH ROW EXECUTE FUNCTION protect_artifact_attempt_identity();

ALTER TABLE resource_reservations DROP CONSTRAINT resource_reservations_owner_kind_check;
ALTER TABLE resource_reservations ADD CONSTRAINT resource_reservations_owner_kind_check
 CHECK(owner_kind IN ('ATTEMPT','SESSION_SHARD','ARTIFACT_JOB_ATTEMPT'));

COMMIT;
-- Controller CAS, report schema/hash verification, role ACL and outbox recovery
-- remain required application logic; tables alone do not execute validation/import.
