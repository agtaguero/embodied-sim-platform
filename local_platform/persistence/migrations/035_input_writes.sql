-- Only one immutable input write may be awaiting confirmation for an attempt.
-- The controller records it before sending POST. A missing object alone is not an acknowledgement.
ALTER TABLE remote_attempts ADD COLUMN pending_input text
    CHECK (pending_input IS NULL OR (pending_input IN ('Secret', 'ConfigMap') AND objects_cleaned = 0));
