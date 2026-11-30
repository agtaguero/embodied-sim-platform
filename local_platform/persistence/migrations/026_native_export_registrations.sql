CREATE TABLE native_export_registrations (
    id text PRIMARY KEY,
    job_id text NOT NULL REFERENCES generation_jobs(job_id),
    phase text NOT NULL DEFAULT 'QUEUED' CHECK (phase IN ('QUEUED','ACTIVE','SUCCEEDED','FAILED','EXPIRED')),
    error text,
    error_status integer CHECK (error_status BETWEEN 400 AND 599),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz
);
CREATE UNIQUE INDEX native_export_current ON native_export_registrations(job_id)
    WHERE phase IN ('QUEUED','ACTIVE','SUCCEEDED');
CREATE INDEX native_export_history ON native_export_registrations(job_id,created_at DESC,id DESC);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON native_export_registrations
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER a_controller_term BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON native_export_registrations
    FOR EACH STATEMENT EXECUTE FUNCTION fence_controller_write();

CREATE FUNCTION project_native_export_registration() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' OR NEW.phase IS DISTINCT FROM OLD.phase THEN
        PERFORM sync_business_work('native-export',NEW.id,NEW.phase);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER queue_native_export AFTER INSERT OR UPDATE OF phase ON native_export_registrations
    FOR EACH ROW EXECUTE FUNCTION project_native_export_registration();
REVOKE ALL ON FUNCTION project_native_export_registration() FROM PUBLIC;

ALTER FUNCTION expire_business_source(uuid) RENAME TO expire_prior_native_export_source;
CREATE FUNCTION expire_business_source(candidate uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
DECLARE item business_work;
BEGIN
    SELECT * INTO item FROM business_work WHERE id=candidate;
    IF item.lane IS DISTINCT FROM 'native-export' THEN RETURN expire_prior_native_export_source(candidate); END IF;
    PERFORM 1 FROM native_export_registrations WHERE id=item.source_id FOR UPDATE;
    SELECT * INTO item FROM business_work WHERE id=candidate AND state IN ('QUEUED','DISPATCHED','ACTIVE')
        AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS(
        SELECT 1 FROM input_reservations WHERE parent_work_id=candidate AND uses_parent_slot)) FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=item.id AND uses_parent_slot;
    UPDATE native_export_registrations SET phase='EXPIRED',error='官方导出排队超时',error_status=409,
        finished_at=clock_timestamp() WHERE id=item.source_id AND phase IN ('QUEUED','ACTIVE');
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION expire_business_source(uuid) FROM PUBLIC;
