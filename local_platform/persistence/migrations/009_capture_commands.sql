-- One public session can move between API replicas. A process restart never assigns
-- a new sequence to a command whose delivery was uncertain.
CREATE TABLE capture_token_key (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), secret bytea NOT NULL
);
INSERT INTO capture_token_key(secret) VALUES(uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid()));
CREATE TABLE capture_requests (
    id text PRIMARY KEY CHECK(id ~ '^cap-[0-9a-f]{32}$'),
    kind text NOT NULL CHECK(kind IN ('recipe','composed')),
    request_key text NOT NULL, request_sha text NOT NULL, request jsonb NOT NULL,
    phase text NOT NULL DEFAULT 'QUEUED' CHECK(phase IN ('QUEUED','ACTIVE','RECOVERY_REQUIRED','SUCCEEDED','FAILED','EXPIRED','CANCELLED')),
    public_state jsonb, initial_response jsonb, recovery jsonb, cancel_requested boolean NOT NULL DEFAULT false,
    revision bigint NOT NULL DEFAULT 0, last_sequence bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), started_at timestamptz,
    last_contact_at timestamptz, error_status integer, error_detail text,
    UNIQUE(kind,request_key)
);
CREATE TABLE capture_commands (
    session_id text NOT NULL REFERENCES capture_requests(id),
    command_id uuid NOT NULL, sequence bigint NOT NULL, worker_sequence bigint, expected_revision bigint NOT NULL,
    request jsonb NOT NULL, state text NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','DELIVERING','DONE','REJECTED','UNKNOWN')),
    response jsonb, error_status integer, error_detail text, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(session_id,command_id), UNIQUE(session_id,sequence)
);
CREATE INDEX capture_command_delivery ON capture_commands(session_id,sequence) WHERE state IN ('PENDING','DELIVERING','UNKNOWN');
CREATE FUNCTION project_capture_request() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' OR NEW.phase IS DISTINCT FROM OLD.phase THEN
        PERFORM sync_business_work('capture',NEW.id,NEW.phase);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER capture_queue AFTER INSERT OR UPDATE OF phase ON capture_requests
    FOR EACH ROW EXECUTE FUNCTION project_capture_request();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON capture_requests
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON capture_commands
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
ALTER FUNCTION expire_business_source(uuid) RENAME TO expire_domain_business_source;
CREATE FUNCTION expire_business_source(candidate uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE item business_work;
BEGIN
    SELECT * INTO item FROM business_work WHERE id=candidate;
    IF item.lane IS DISTINCT FROM 'capture' THEN RETURN expire_domain_business_source(candidate); END IF;
    PERFORM 1 FROM capture_requests WHERE id=item.source_id FOR UPDATE;
    SELECT * INTO item FROM business_work WHERE id=candidate AND state IN ('QUEUED','DISPATCHED','ACTIVE')
        AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS(
        SELECT 1 FROM input_reservations WHERE parent_work_id=candidate AND uses_parent_slot)) FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=item.id AND uses_parent_slot;
    UPDATE capture_requests SET phase='EXPIRED',error_status=409,error_detail='QUEUE_DEADLINE'
        WHERE id=item.source_id;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION expire_business_source(uuid),expire_domain_business_source(uuid) FROM PUBLIC;
CREATE FUNCTION fence_capture_cancel() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF NEW.cancel_requested AND NOT OLD.cancel_requested THEN
        PERFORM sync_business_work('capture',NEW.id,'CANCELLING');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER capture_cancel AFTER UPDATE OF cancel_requested ON capture_requests
    FOR EACH ROW EXECUTE FUNCTION fence_capture_cancel();
