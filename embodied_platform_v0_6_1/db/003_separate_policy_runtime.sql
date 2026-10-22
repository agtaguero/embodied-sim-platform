-- 0.6 reference migration, NOT executed against PostgreSQL in this delivery.
-- Apply after 001,002 in a test database first. Published 0.5 history stays immutable.
BEGIN;
CREATE TABLE policy_execution_pairs (
 attempt_id text PRIMARY KEY REFERENCES attempts(attempt_id),
 project_id text NOT NULL, run_id text NOT NULL,
 policy_epoch text NOT NULL UNIQUE,
 execution_profile_id text NOT NULL REFERENCES catalog_releases(release_id),
 policy_runtime_release_id text NOT NULL REFERENCES catalog_releases(release_id),
 policy_spec_artifact_id text NOT NULL REFERENCES artifacts(artifact_id),
 policy_spec_sha256 char(64) NOT NULL,
 model_id text NOT NULL, model_manifest_sha256 char(64) NOT NULL,
 state text NOT NULL CHECK(state IN ('RESERVED','STARTING_POLICY','STARTING_ENV','READY','RUNNING','STOPPING','CLOSED','FAILED')),
 policy_pod_name text, policy_pod_uid text, environment_job_name text,
 service_name text, endpoint text,
 startup_deadline timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), stopped_at timestamptz,
 FOREIGN KEY(project_id,run_id,attempt_id) REFERENCES attempts(project_id,run_id,attempt_id),
 FOREIGN KEY(project_id,model_id) REFERENCES models(project_id,model_id),
 FOREIGN KEY(project_id,policy_spec_artifact_id) REFERENCES artifacts(owner_project_id,artifact_id)
);
CREATE INDEX policy_pairs_reconcile ON policy_execution_pairs(state,startup_deadline)
 WHERE state NOT IN ('CLOSED','FAILED');
-- One ATTEMPT reservation contains both roles' total resources. Role accounting is explicit.
ALTER TABLE resource_reservations ADD COLUMN role_resources jsonb;
-- Do not recompute active legacy reservations from current profiles; migrate explicitly.
CREATE FUNCTION protect_policy_pair_v06() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.project_id IS DISTINCT FROM OLD.project_id OR
    NEW.run_id IS DISTINCT FROM OLD.run_id OR
    NEW.attempt_id IS DISTINCT FROM OLD.attempt_id OR
    NEW.policy_spec_artifact_id IS DISTINCT FROM OLD.policy_spec_artifact_id OR
    NEW.policy_epoch IS DISTINCT FROM OLD.policy_epoch OR
    NEW.execution_profile_id IS DISTINCT FROM OLD.execution_profile_id OR
    NEW.policy_runtime_release_id IS DISTINCT FROM OLD.policy_runtime_release_id OR
    NEW.policy_spec_sha256 IS DISTINCT FROM OLD.policy_spec_sha256 OR
    NEW.model_id IS DISTINCT FROM OLD.model_id OR
    NEW.model_manifest_sha256 IS DISTINCT FROM OLD.model_manifest_sha256 THEN
  RAISE EXCEPTION 'policy identity immutable; allocate a new attempt';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_policy_pair BEFORE UPDATE ON policy_execution_pairs
 FOR EACH ROW EXECUTE FUNCTION protect_policy_pair_v06();
-- Uniqueness applies to active published pair selection, while retired historical pairs remain readable.
CREATE UNIQUE INDEX unique_published_policy_pair ON catalog_releases
 ((payload->>'compatibility_profile_id'),(payload->>'policy_adapter_release_id'))
 WHERE kind='evaluation-execution-profiles' AND status='PUBLISHED';
COMMIT;
