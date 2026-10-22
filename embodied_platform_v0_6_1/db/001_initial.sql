-- PostgreSQL initial reference migration; apply 001 through 004 for this baseline.
-- Execute in a new database under DBA review. NOT executed against PostgreSQL here.
-- IDs are application-issued opaque strings; UTC timestamptz everywhere.
BEGIN;
CREATE TABLE projects (
 project_id text PRIMARY KEY, name text NOT NULL,
 gpu_quota integer NOT NULL DEFAULT 0 CHECK(gpu_quota>=0),
 env_quota integer NOT NULL DEFAULT 32 CHECK(env_quota>=0)
);
CREATE TABLE project_members (
 project_id text NOT NULL REFERENCES projects, subject_id text NOT NULL,
 role text NOT NULL CHECK(role IN ('VIEWER','DEVELOPER','ADMIN')),
 PRIMARY KEY(project_id,subject_id)
);
CREATE TABLE catalog_releases (
 release_id text PRIMARY KEY, kind text NOT NULL,
 status text NOT NULL CHECK(status IN ('DRAFT','PUBLISHED','RETIRED')),
 contract_version text NOT NULL, content_sha256 char(64) NOT NULL,
 payload jsonb NOT NULL, is_mock boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE catalog_entitlements (
 project_id text NOT NULL REFERENCES projects, release_id text NOT NULL REFERENCES catalog_releases,
 PRIMARY KEY(project_id,release_id)
);
CREATE FUNCTION protect_release() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (OLD.status='PUBLISHED' AND NEW.status='DRAFT') OR
    (OLD.status='RETIRED' AND NEW.status<>'RETIRED') THEN
  RAISE EXCEPTION 'published catalog release cannot return to draft or be reactivated';
 END IF;
 IF OLD.status IN ('PUBLISHED','RETIRED') AND (NEW.payload IS DISTINCT FROM OLD.payload OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR NEW.release_id IS DISTINCT FROM OLD.release_id OR NEW.kind IS DISTINCT FROM OLD.kind OR NEW.contract_version IS DISTINCT FROM OLD.contract_version OR NEW.is_mock IS DISTINCT FROM OLD.is_mock) THEN
  RAISE EXCEPTION 'immutable published catalog release';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_release BEFORE UPDATE ON catalog_releases FOR EACH ROW EXECUTE FUNCTION protect_release();
CREATE TABLE artifacts (
 artifact_id text PRIMARY KEY, owner_project_id text NOT NULL REFERENCES projects,
 purpose text NOT NULL, state text NOT NULL CHECK(state IN ('UPLOADING','VALIDATING','READY','REJECTED')),
 sha256 char(64) NOT NULL, size_bytes bigint NOT NULL CHECK(size_bytes>=0),
 object_key text NOT NULL UNIQUE, object_version text,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(owner_project_id,artifact_id)
);
CREATE TABLE artifact_grants (
 artifact_id text NOT NULL REFERENCES artifacts, project_id text NOT NULL REFERENCES projects,
 source_release_id text REFERENCES catalog_releases,
 PRIMARY KEY(artifact_id,project_id)
);
CREATE TABLE models (
 project_id text NOT NULL REFERENCES projects, model_id text NOT NULL,
 state text NOT NULL CHECK(state IN ('VALIDATING','READY','REJECTED')),
 weights_artifact_id text NOT NULL, config_artifact_id text NOT NULL,
 policy_adapter_release_id text NOT NULL REFERENCES catalog_releases,
 io_profile_id text NOT NULL REFERENCES catalog_releases,
 manifest jsonb NOT NULL, validation_artifact_id text REFERENCES artifacts,
 PRIMARY KEY(project_id,model_id),
 FOREIGN KEY(project_id,weights_artifact_id) REFERENCES artifacts(owner_project_id,artifact_id),
 FOREIGN KEY(project_id,config_artifact_id) REFERENCES artifacts(owner_project_id,artifact_id)
);
CREATE TABLE runs (
 project_id text NOT NULL REFERENCES projects, run_id text NOT NULL,
 kind text NOT NULL CHECK(kind IN ('EVALUATION','GENERATION','DATASET_IMPORT')),
 state text NOT NULL CHECK(state IN ('QUEUED','PROVISIONING','RUNNING','FINALIZING','SUCCEEDED','PARTIALLY_SUCCEEDED','FAILED','CANCEL_REQUESTED','CANCELLED')),
 request_spec jsonb NOT NULL, frozen_plan_sha256 char(64) NOT NULL,
 report_artifact_id text REFERENCES artifacts,
 completed bigint NOT NULL DEFAULT 0 CHECK(completed>=0), planned bigint NOT NULL CHECK(planned>=0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id,run_id), CHECK(completed<=planned)
);
CREATE TABLE run_units (
 unit_id text PRIMARY KEY, project_id text NOT NULL, run_id text NOT NULL,
 member_id text NOT NULL, compatibility_profile_id text NOT NULL REFERENCES catalog_releases,
 frozen_unit_plan jsonb NOT NULL, unit_plan_sha256 char(64) NOT NULL,
 FOREIGN KEY(project_id,run_id) REFERENCES runs,
 UNIQUE(project_id,run_id,unit_id)
);
CREATE TABLE planned_cases (
 project_id text NOT NULL, run_id text NOT NULL, member_id text NOT NULL,
 compatibility_profile_id text NOT NULL REFERENCES catalog_releases,
 case_id text NOT NULL, repeat_id integer NOT NULL CHECK(repeat_id>=0), unit_id text NOT NULL,
 case_spec jsonb NOT NULL,
 PRIMARY KEY(project_id,run_id,member_id,compatibility_profile_id,case_id,repeat_id),
 FOREIGN KEY(project_id,run_id,unit_id) REFERENCES run_units(project_id,run_id,unit_id)
);
CREATE TABLE attempts (
 attempt_id text PRIMARY KEY, project_id text NOT NULL, run_id text NOT NULL, unit_id text NOT NULL,
 attempt_index integer NOT NULL CHECK(attempt_index>=1),
 state text NOT NULL CHECK(state IN ('CREATED','CLAIMED','RUNNING','COMPLETED','INFRASTRUCTURE_FAILURE','CONFIGURATION_FAILURE','CANCELLED')),
 runtime_bundle_release_id text NOT NULL REFERENCES catalog_releases,
 run_spec_artifact_id text NOT NULL REFERENCES artifacts, run_spec_sha256 char(64) NOT NULL,
 pod_uid text, instance_id text, lease_generation bigint NOT NULL DEFAULT 0,
 fence_token_hash char(64), lease_expires_at timestamptz,
 FOREIGN KEY(project_id,run_id,unit_id) REFERENCES run_units(project_id,run_id,unit_id),
 UNIQUE(unit_id,attempt_index), UNIQUE(project_id,run_id,attempt_id)
);
CREATE TABLE episode_results (
 project_id text NOT NULL, run_id text NOT NULL, member_id text NOT NULL,
 compatibility_profile_id text NOT NULL, case_id text NOT NULL, repeat_id integer NOT NULL,
 attempt_id text NOT NULL, logical_result_id text NOT NULL UNIQUE,
 result_sha256 char(64) NOT NULL, payload jsonb NOT NULL,
 outcome text NOT NULL CHECK(outcome IN ('SUCCESS','TASK_FAILURE','POLICY_ERROR')),
 accepted_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id,run_id,member_id,compatibility_profile_id,case_id,repeat_id),
 FOREIGN KEY(project_id,run_id,member_id,compatibility_profile_id,case_id,repeat_id) REFERENCES planned_cases,
 FOREIGN KEY(project_id,run_id,attempt_id) REFERENCES attempts(project_id,run_id,attempt_id)
);
CREATE TABLE datasets (
 project_id text NOT NULL REFERENCES projects, dataset_id text NOT NULL,
 state text NOT NULL CHECK(state IN ('BUILDING','READY','REJECTED','PARTIAL')),
 manifest jsonb NOT NULL, manifest_sha256 char(64),
 PRIMARY KEY(project_id,dataset_id)
);
CREATE TABLE source_families (
 source_family_id text PRIMARY KEY,
 owner_project_id text NOT NULL REFERENCES projects,
 source_fingerprint char(64) NOT NULL,
 split text NOT NULL CHECK(split IN ('TRAIN','DEV','TEST')),
 UNIQUE(owner_project_id,source_fingerprint)
);
CREATE TABLE dataset_lineage (
 project_id text NOT NULL, dataset_id text NOT NULL, source_family_id text NOT NULL REFERENCES source_families,
 parent_episode_id text, candidate_id text NOT NULL,
 PRIMARY KEY(project_id,dataset_id,candidate_id),
 FOREIGN KEY(project_id,dataset_id) REFERENCES datasets
);
CREATE TABLE sessions (
 project_id text NOT NULL REFERENCES projects, session_id text NOT NULL,
 state text NOT NULL CHECK(state IN ('ALLOCATING','READY','RUNNING','RECOVERING','DRAINING','CLOSED','EXPIRED','FAILED')),
 compatibility_profile_id text NOT NULL REFERENCES catalog_releases,
 training_preset_id text NOT NULL REFERENCES catalog_releases,
 request_spec jsonb NOT NULL, lease_expires_at timestamptz NOT NULL,
 hard_deadline timestamptz NOT NULL, step_budget bigint NOT NULL CHECK(step_budget>0),
 PRIMARY KEY(project_id,session_id), CHECK(lease_expires_at<=hard_deadline)
);
CREATE TABLE session_shards (
 project_id text NOT NULL, session_id text NOT NULL, shard_id text NOT NULL,
 worker_epoch text NOT NULL, state text NOT NULL, num_envs integer NOT NULL CHECK(num_envs>0),
 pod_uid text, endpoint text, allocated_step_tokens bigint NOT NULL DEFAULT 0,
 PRIMARY KEY(project_id,session_id,shard_id), UNIQUE(worker_epoch),
 FOREIGN KEY(project_id,session_id) REFERENCES sessions
);
CREATE TABLE resource_reservations (
 reservation_id text PRIMARY KEY, project_id text NOT NULL REFERENCES projects,
 owner_kind text NOT NULL CHECK(owner_kind IN ('ATTEMPT','SESSION_SHARD')),
 owner_id text NOT NULL, env_count integer NOT NULL CHECK(env_count>=0),
 gpu_count integer NOT NULL CHECK(gpu_count>=0), released_at timestamptz,
 UNIQUE(owner_kind,owner_id)
);
CREATE TABLE idempotency_records (
 project_id text NOT NULL REFERENCES projects, method text NOT NULL, path text NOT NULL, idempotency_key text NOT NULL,
 request_sha256 char(64) NOT NULL, response_status integer, response_body jsonb,
 state text NOT NULL CHECK(state IN ('IN_PROGRESS','COMPLETED')),
 expires_at timestamptz NOT NULL,
 PRIMARY KEY(project_id,method,path,idempotency_key)
);
CREATE TABLE outbox (
 event_id text PRIMARY KEY, event_type text NOT NULL, aggregate_id text NOT NULL,
 payload jsonb NOT NULL, available_at timestamptz NOT NULL DEFAULT now(),
 lease_owner text, lease_expires_at timestamptz, delivered_at timestamptz,
 attempt_count integer NOT NULL DEFAULT 0
);
CREATE INDEX outbox_pending ON outbox(available_at) WHERE delivered_at IS NULL;
CREATE INDEX attempts_expired ON attempts(lease_expires_at) WHERE state IN ('CLAIMED','RUNNING');
CREATE INDEX runs_listing ON runs(project_id,created_at,run_id);
CREATE INDEX reservations_active ON resource_reservations(project_id) WHERE released_at IS NULL;
COMMIT;
