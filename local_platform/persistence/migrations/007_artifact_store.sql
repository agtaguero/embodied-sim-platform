CREATE TABLE artifact_series (
    project_id text NOT NULL,
    artifact_id uuid NOT NULL,
    owner_id text NOT NULL,
    last_revision bigint NOT NULL DEFAULT 0 CHECK(last_revision>=0),
    PRIMARY KEY(project_id,artifact_id)
);
CREATE TABLE artifact_uploads (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    actor_id text NOT NULL,
    request_key text NOT NULL,
    request_sha256 text NOT NULL CHECK(request_sha256 ~ '^[0-9a-f]{64}$'),
    artifact_id uuid NOT NULL,
    artifact_revision bigint NOT NULL CHECK(artifact_revision>0),
    provenance_kind text NOT NULL CHECK(provenance_kind IN ('USER_UPLOAD','IMPORT','ATTEMPT')),
    provenance jsonb NOT NULL,
    task_id uuid REFERENCES tasks(id),
    attempt_id text REFERENCES remote_attempts(attempt_id),
    attempt_fence bigint,
    pod_uid text,
    declared_bytes bigint NOT NULL CHECK(declared_bytes>=0),
    file_count integer NOT NULL CHECK(file_count>=0),
    state text NOT NULL DEFAULT 'OPEN' CHECK(state IN ('OPEN','SEALED','COMMITTED','DISCARDED')),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(project_id,artifact_id) REFERENCES artifact_series,
    UNIQUE(project_id,artifact_id,artifact_revision),
    UNIQUE(project_id,actor_id,request_key),
    CHECK((provenance_kind='ATTEMPT')=(task_id IS NOT NULL AND attempt_id IS NOT NULL AND attempt_fence IS NOT NULL AND pod_uid IS NOT NULL))
);
CREATE UNIQUE INDEX one_attempt_upload ON artifact_uploads(attempt_id) WHERE provenance_kind='ATTEMPT' AND state<>'DISCARDED';
CREATE INDEX artifact_upload_expiry ON artifact_uploads(expires_at,id) WHERE state IN ('OPEN','SEALED');
CREATE TABLE artifact_upload_files (
    upload_id uuid NOT NULL REFERENCES artifact_uploads(id),
    path text NOT NULL,
    object_key text NOT NULL UNIQUE,
    size_bytes bigint NOT NULL CHECK(size_bytes>=0),
    sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
    version_id text CHECK(version_id IS NULL OR version_id NOT IN ('','null')),
    multipart_state text NOT NULL DEFAULT 'NONE' CHECK(multipart_state IN ('NONE','CREATING','OPEN','COMPLETING','COMPLETE','ABORTED')),
    multipart_id text,
    part_size bigint NOT NULL CHECK(part_size>=5242880),
    PRIMARY KEY(upload_id,path)
);
CREATE TABLE artifact_upload_parts (
    upload_id uuid NOT NULL,
    path text NOT NULL,
    part_number integer NOT NULL CHECK(part_number BETWEEN 1 AND 10000),
    etag text NOT NULL,
    size_bytes bigint NOT NULL CHECK(size_bytes>=0),
    PRIMARY KEY(upload_id,path,part_number),
    FOREIGN KEY(upload_id,path) REFERENCES artifact_upload_files
);
CREATE TABLE artifact_revisions (
    project_id text NOT NULL,
    artifact_id uuid NOT NULL,
    revision bigint NOT NULL CHECK(revision>0),
    upload_id uuid NOT NULL UNIQUE REFERENCES artifact_uploads,
    manifest jsonb NOT NULL,
    manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[0-9a-f]{64}$'),
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id,artifact_id,revision),
    FOREIGN KEY(project_id,artifact_id,revision) REFERENCES artifact_uploads(project_id,artifact_id,artifact_revision)
);
CREATE TRIGGER immutable_object_revision BEFORE UPDATE OR DELETE ON artifact_revisions FOR EACH ROW
    EXECUTE FUNCTION reject_retained_change('Sealed artifact revisions are immutable');
CREATE TABLE historical_artifact_refs (
    source_id uuid NOT NULL,
    legacy_path text NOT NULL,
    project_id text NOT NULL,
    artifact_id uuid NOT NULL,
    revision bigint NOT NULL,
    sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
    file_path text NOT NULL,
    PRIMARY KEY(source_id,legacy_path),
    FOREIGN KEY(project_id,artifact_id,revision) REFERENCES artifact_revisions
);
CREATE TABLE artifact_gc (
    object_key text NOT NULL,
    version_id text NOT NULL CHECK(version_id NOT IN ('','null')),
    upload_id uuid NOT NULL REFERENCES artifact_uploads,
    removed_at timestamptz,
    PRIMARY KEY(object_key,version_id)
);
DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['artifact_series','artifact_uploads','artifact_upload_files','artifact_upload_parts',
        'artifact_revisions','historical_artifact_refs','artifact_gc'] LOOP
        EXECUTE format('CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON %I
                FOR EACH STATEMENT EXECUTE FUNCTION sim_platform.guard_remote_authority()',name);
    END LOOP;
END $$;
ALTER TABLE result_candidates ADD COLUMN artifact_upload_id uuid REFERENCES artifact_uploads;
ALTER TABLE publications ADD COLUMN artifact_upload_id uuid REFERENCES artifact_uploads;

ALTER TABLE artifact_uploads ADD COLUMN gc_checked_at timestamptz;
ALTER TABLE artifact_uploads ADD FOREIGN KEY(task_id,attempt_id) REFERENCES task_attempts(task_id,attempt_id);
ALTER TABLE artifact_uploads ADD CHECK(provenance_kind='ATTEMPT' OR
    (task_id IS NULL AND attempt_id IS NULL AND attempt_fence IS NULL AND pod_uid IS NULL));
CREATE FUNCTION artifact_state_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.state<>'OPEN' THEN RAISE EXCEPTION 'New upload must be open'; END IF;
        RETURN NEW;
    END IF;
    IF OLD.state=NEW.state THEN RETURN NEW; END IF;
    IF OLD.state IN ('DISCARDED','COMMITTED') OR NEW.state='OPEN' THEN
        RAISE EXCEPTION 'Closed artifact upload is immutable';
    END IF;
    IF NEW.state IN ('SEALED','COMMITTED') AND NOT EXISTS(SELECT 1 FROM artifact_revisions WHERE upload_id=NEW.id) THEN
        RAISE EXCEPTION 'No verified artifact manifest';
    END IF;
    IF NEW.state='COMMITTED' AND NEW.provenance_kind='ATTEMPT' AND
        (OLD.state<>'SEALED' OR NOT EXISTS(SELECT 1 FROM publications WHERE task_id=NEW.task_id
             AND attempt_id=NEW.attempt_id AND artifact_upload_id=NEW.id)) THEN
        RAISE EXCEPTION 'Worker output requires a committed fenced publication';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER artifact_state_guard BEFORE INSERT OR UPDATE OF state ON artifact_uploads
    FOR EACH ROW EXECUTE FUNCTION artifact_state_guard();
CREATE FUNCTION artifact_file_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='UPDATE' AND OLD.version_id IS NOT NULL AND NEW.version_id IS DISTINCT FROM OLD.version_id THEN
        RAISE EXCEPTION 'A sealed file version cannot be replaced';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM artifact_uploads WHERE id=NEW.upload_id AND state='OPEN' AND expires_at>clock_timestamp()) THEN
        RAISE EXCEPTION 'Upload session is closed';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER artifact_file_guard BEFORE INSERT OR UPDATE ON artifact_upload_files
    FOR EACH ROW EXECUTE FUNCTION artifact_file_guard();

CREATE TRIGGER immutable_historical_ref BEFORE UPDATE OR DELETE ON historical_artifact_refs
    FOR EACH ROW EXECUTE FUNCTION reject_retained_change('Historical artifact mappings are immutable');
