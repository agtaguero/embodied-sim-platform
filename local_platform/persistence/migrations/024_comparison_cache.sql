-- Derived comparison snapshots form one bounded cache across API replicas.
CREATE TABLE comparison_reports (
    id text PRIMARY KEY CHECK (id ~ '^pcr-[0-9a-f]{64}$'),
    metadata_sha text NOT NULL CHECK (metadata_sha ~ '^[0-9a-f]{64}$'),
    metadata bytea CHECK (octet_length(metadata) BETWEEN 1 AND 16777216),
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    storage_bytes bigint NOT NULL CHECK (
        (metadata IS NULL AND storage_bytes=0) OR (metadata IS NOT NULL AND storage_bytes >= octet_length(metadata)))
);
CREATE TABLE comparison_report_chunks (
    report_id text NOT NULL REFERENCES comparison_reports ON DELETE CASCADE,
    member text NOT NULL CHECK (member IN ('index.sqlite3','report.json')),
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    contents bytea NOT NULL CHECK (octet_length(contents) BETWEEN 1 AND 1048576),
    PRIMARY KEY (report_id, member, ordinal)
);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON comparison_reports
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR DELETE ON comparison_report_chunks
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
