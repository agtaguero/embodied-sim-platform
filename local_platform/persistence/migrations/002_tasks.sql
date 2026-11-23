CREATE TABLE tasks (
    id uuid PRIMARY KEY,
    project_id text NOT NULL,
    actor_id text NOT NULL,
    scope text NOT NULL,
    source_id text NOT NULL,
    result_kind text NOT NULL CHECK (result_kind IN ('ARTIFACT','VALIDATION')),
    status text NOT NULL CHECK (status IN ('QUEUED','STARTING','RUNNING','FINALIZING','CANCELLING',
        'RECOVERY_REQUIRED','SUCCEEDED','FAILED','CANCELLED','EXPIRED')),
    desired_state text NOT NULL DEFAULT 'RUN' CHECK (desired_state IN ('RUN','CANCEL')),
    pool_id text NOT NULL,
    priority integer NOT NULL DEFAULT 0,
    spec text NOT NULL CHECK (jsonb_typeof(spec::jsonb)='object'),
    spec_digest text NOT NULL CHECK (spec_digest ~ '^[0-9a-f]{64}$'),
    profile_digest text NOT NULL CHECK (profile_digest ~ '^[0-9a-f]{64}$'),
    queue_deadline_at timestamptz NOT NULL,
    startup_deadline_at timestamptz,
    run_deadline_at timestamptz,
    finalize_deadline_at timestamptz,
    stop_reason text,
    current_attempt_id text REFERENCES remote_attempts(attempt_id),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (project_id,scope,source_id)
);
CREATE TRIGGER task_revision BEFORE UPDATE ON tasks FOR EACH ROW EXECUTE FUNCTION bump_revision();
CREATE INDEX queued_tasks ON tasks(pool_id,project_id,priority DESC,created_at,id) WHERE status='QUEUED';
CREATE INDEX task_queue_deadline ON tasks(queue_deadline_at) WHERE status='QUEUED';
CREATE INDEX task_startup_deadline ON tasks(startup_deadline_at) WHERE status='STARTING';
CREATE INDEX task_run_deadline ON tasks(run_deadline_at) WHERE status='RUNNING';
CREATE INDEX task_finalize_deadline ON tasks(finalize_deadline_at) WHERE status='FINALIZING';

CREATE TABLE task_attempts (
    task_id uuid NOT NULL REFERENCES tasks(id),
    attempt_no bigint NOT NULL CHECK (attempt_no > 0),
    attempt_id text NOT NULL UNIQUE REFERENCES remote_attempts(attempt_id),
    reclaimed boolean NOT NULL DEFAULT false,
    PRIMARY KEY(task_id,attempt_no),
    UNIQUE(task_id,attempt_id)
);
CREATE UNIQUE INDEX one_unreclaimed_task_attempt ON task_attempts(task_id) WHERE NOT reclaimed;
ALTER TABLE remote_attempts ADD COLUMN task_id uuid;
ALTER TABLE remote_attempts ADD CONSTRAINT remote_attempt_task_membership
    FOREIGN KEY (task_id,attempt_id) REFERENCES task_attempts(task_id,attempt_id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE tasks ADD CONSTRAINT current_attempt_belongs_to_task
    FOREIGN KEY (id,current_attempt_id) REFERENCES task_attempts(task_id,attempt_id) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE queue_limits (
    category text NOT NULL CHECK (category IN ('global','project')),
    name text NOT NULL,
    capacity integer NOT NULL CHECK (capacity > 0),
    queued integer NOT NULL DEFAULT 0 CHECK (queued >= 0),
    accepting boolean NOT NULL DEFAULT true,
    queue_wait_seconds integer NOT NULL CHECK (queue_wait_seconds > 0),
    PRIMARY KEY(category,name)
);
-- Installation defaults for the current single-team API. Existing tasks retain their frozen deadline.
INSERT INTO queue_limits(category,name,capacity,queue_wait_seconds) VALUES
    ('global','global',512,86400),('project','default',256,86400);

CREATE TABLE submissions (
    project_id text NOT NULL, actor_id text NOT NULL, operation text NOT NULL, key text NOT NULL,
    request_digest text NOT NULL, task_id uuid NOT NULL REFERENCES tasks(id),
    receipt jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id,actor_id,operation,key)
);
CREATE TABLE task_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id uuid NOT NULL REFERENCES tasks(id),
    revision bigint NOT NULL, event_type text NOT NULL, payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(task_id,revision)
);
CREATE INDEX task_event_cursor ON task_events(task_id,event_id);
CREATE TABLE outbox (
    event_id bigint PRIMARY KEY REFERENCES task_events(event_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at timestamptz
);
CREATE TABLE worker_leases (
    attempt_id text PRIMARY KEY REFERENCES remote_attempts(attempt_id), pod_uid text NOT NULL, token_hash text NOT NULL,
    state text NOT NULL CHECK (state IN ('ACTIVE','RELEASED','REVOKED','EXPIRED')),
    expires_at timestamptz NOT NULL, last_heartbeat_at timestamptz NOT NULL
);
CREATE TABLE observed_pods (
    attempt_id text NOT NULL REFERENCES remote_attempts(attempt_id), pod_uid text NOT NULL, job_uid text NOT NULL,
    node_name text, spec_digest text NOT NULL, eligible boolean NOT NULL DEFAULT false,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(attempt_id,pod_uid)
);
CREATE TABLE reclamation_evidence (
    attempt_id text NOT NULL, pod_uid text NOT NULL, evidence_digest text NOT NULL, evidence jsonb NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(attempt_id,pod_uid,evidence_digest),
    FOREIGN KEY(attempt_id,pod_uid) REFERENCES observed_pods(attempt_id,pod_uid)
);
CREATE TABLE result_candidates (
    attempt_id text PRIMARY KEY REFERENCES remote_attempts(attempt_id),
    task_id uuid NOT NULL REFERENCES tasks(id), pod_uid text NOT NULL, attempt_fence bigint NOT NULL,
    result_digest text NOT NULL, outcome text NOT NULL, manifest_digest text,
    receipt_revision bigint NOT NULL, accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(task_id,attempt_id), FOREIGN KEY(task_id,attempt_id) REFERENCES task_attempts(task_id,attempt_id)
);
CREATE TABLE artifact_manifests (
    digest text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
    manifest jsonb NOT NULL, byte_count bigint NOT NULL CHECK (byte_count >= 0),
    file_count bigint NOT NULL CHECK (file_count >= 0),
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE publications (
    task_id uuid NOT NULL REFERENCES tasks(id),
    result_slot text NOT NULL, attempt_id text NOT NULL UNIQUE REFERENCES result_candidates(attempt_id),
    manifest_digest text NOT NULL REFERENCES artifact_manifests(digest), commit_revision bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(task_id,result_slot), FOREIGN KEY(task_id,attempt_id) REFERENCES result_candidates(task_id,attempt_id)
);
