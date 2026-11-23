CREATE TABLE dataset_import_requests (
    request_id text PRIMARY KEY,
    task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
    archive_sha256 text NOT NULL CHECK (archive_sha256 ~ '^[0-9a-f]{64}$'),
    dataset_id text UNIQUE,
    registration_warning text,
    error text,
    retry_at timestamptz,
    publication_deadline timestamptz,
    preview jsonb,
    CHECK (dataset_id IS NULL OR error IS NULL),
    CHECK (preview IS NULL OR dataset_id IS NOT NULL)
);
CREATE INDEX unfinished_dataset_imports ON dataset_import_requests(retry_at,task_id)
    WHERE dataset_id IS NULL AND error IS NULL;
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON dataset_import_requests
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
