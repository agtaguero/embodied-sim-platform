-- Correlate the durable intent before a write with its final upstream status.
-- Rows written by earlier gateways keep their original independent identity.
-- The gateway sets the ID transaction-locally; its existing column INSERT grant suffices.
ALTER TABLE workbench_access_events ADD COLUMN request_id uuid
    DEFAULT nullif(current_setting('sim_platform.workbench_request_id', true), '')::uuid;
CREATE UNIQUE INDEX workbench_access_request_phase
    ON workbench_access_events(request_id, (status = 102)) WHERE request_id IS NOT NULL;
