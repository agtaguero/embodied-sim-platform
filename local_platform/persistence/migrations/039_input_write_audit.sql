-- Only a reclaimed attempt may record the site's decision on its final outstanding input POST.
ALTER TABLE remote_attempts ADD COLUMN input_audit_sha256 text
    CHECK (input_audit_sha256 IS NULL OR
           (input_audit_sha256 ~ '^[0-9a-f]{64}$' AND cleanup_complete=1 AND pending_input IS NULL));
