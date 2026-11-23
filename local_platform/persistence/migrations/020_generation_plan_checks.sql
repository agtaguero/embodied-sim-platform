CREATE TABLE generation_plan_checks (
    id text PRIMARY KEY,
    request_key text NOT NULL UNIQUE,
    request_sha text NOT NULL,
    request jsonb NOT NULL,
    target_sha text NOT NULL,
    phase text NOT NULL DEFAULT 'QUEUED' CHECK (phase IN ('QUEUED','ACTIVE','SUCCEEDED','FAILED','EXPIRED')),
    plan_id text,
    error text,
    error_status integer CHECK (error_status BETWEEN 400 AND 599),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz
);
CREATE INDEX generation_plan_checks_recent ON generation_plan_checks(created_at DESC, id);
CREATE TABLE generation_preflight_cache (
    identity_sha text PRIMARY KEY CHECK (identity_sha ~ '^[a-f0-9]{64}$'),
    attempt_id text NOT NULL REFERENCES remote_attempts(attempt_id),
    result_sha text NOT NULL CHECK (result_sha ~ '^[a-f0-9]{64}$')
);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON generation_plan_checks
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON generation_preflight_cache
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();

CREATE FUNCTION project_generation_plan_check() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' OR NEW.phase IS DISTINCT FROM OLD.phase THEN
        PERFORM sync_business_work('generation-plan',NEW.id,NEW.phase);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER queue_generation_plan_check AFTER INSERT OR UPDATE OF phase ON generation_plan_checks
    FOR EACH ROW EXECUTE FUNCTION project_generation_plan_check();
REVOKE ALL ON FUNCTION project_generation_plan_check() FROM PUBLIC;

ALTER FUNCTION expire_business_source(uuid) RENAME TO expire_schema19_business_source;
CREATE FUNCTION expire_business_source(candidate uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
DECLARE item business_work;
BEGIN
    SELECT * INTO item FROM business_work WHERE id=candidate;
    IF item.lane IS DISTINCT FROM 'generation-plan' THEN RETURN expire_schema19_business_source(candidate); END IF;
    PERFORM 1 FROM generation_plan_checks WHERE id=item.source_id FOR UPDATE;
    SELECT * INTO item FROM business_work WHERE id=candidate AND state IN ('QUEUED','DISPATCHED','ACTIVE')
        AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS(
        SELECT 1 FROM input_reservations WHERE parent_work_id=candidate AND uses_parent_slot)) FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=item.id AND uses_parent_slot;
    UPDATE generation_plan_checks SET phase='EXPIRED',error='QUEUE_DEADLINE',finished_at=clock_timestamp()
        WHERE id=item.source_id AND phase IN ('QUEUED','ACTIVE');
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION expire_business_source(uuid) FROM PUBLIC;
