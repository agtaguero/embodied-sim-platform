-- Closed transfer addresses remain available to GC. Only a live or retained
-- upload holds the logical content request, including any sealed revision.
ALTER TABLE artifact_uploads
    DROP CONSTRAINT artifact_uploads_project_id_actor_id_request_key_key;
CREATE UNIQUE INDEX artifact_upload_live_request
    ON artifact_uploads(project_id, actor_id, request_key) WHERE state <> 'DISCARDED';
CREATE INDEX artifact_upload_request_history
    ON artifact_uploads(project_id, actor_id, request_key, artifact_revision DESC);
