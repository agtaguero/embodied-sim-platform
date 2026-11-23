-- Operators opt in by enrolling the UUID and watermarks of their storage mount.
CREATE TABLE workstation_storage_guard (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    expected_uuid uuid NOT NULL,
    stop_bytes bigint NOT NULL CHECK (stop_bytes > 0),
    warn_bytes bigint NOT NULL CHECK (warn_bytes >= stop_bytes),
    heartbeat_seconds integer NOT NULL CHECK (heartbeat_seconds BETWEEN 1 AND 3600),
    observed_uuid uuid,
    available_bytes bigint CHECK (available_bytes >= 0),
    observed_at timestamptz
);

CREATE FUNCTION storage_admission_open() RETURNS boolean
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT NOT EXISTS (
        SELECT FROM workstation_storage_guard WHERE
          observed_uuid IS DISTINCT FROM expected_uuid OR available_bytes IS NULL OR available_bytes < stop_bytes
          OR observed_at IS NULL OR observed_at + make_interval(secs => heartbeat_seconds) <= clock_timestamp()
    );
$$;

CREATE FUNCTION report_workstation_storage(actual_uuid uuid, available bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM domain_authority WHERE singleton AND state='ACTIVE' FOR SHARE) THEN
        RETURN;
    END IF;
    UPDATE workstation_storage_guard SET observed_uuid=actual_uuid, available_bytes=available,
        observed_at=clock_timestamp() WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION 'This authority has no enrolled storage volume'; END IF;
END $$;

CREATE FUNCTION guard_workstation_admission() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF NOT storage_admission_open() THEN
        RAISE EXCEPTION USING ERRCODE='P0503', MESSAGE='STORAGE_ADMISSION_PAUSED';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER require_storage_for_task BEFORE INSERT ON tasks
    FOR EACH ROW EXECUTE FUNCTION guard_workstation_admission();
CREATE TRIGGER require_storage_for_work BEFORE INSERT ON business_work
    FOR EACH ROW WHEN (NEW.state IN ('QUEUED','DISPATCHED','ACTIVE')) EXECUTE FUNCTION guard_workstation_admission();
CREATE TRIGGER require_storage_for_input BEFORE INSERT ON input_reservations
    FOR EACH ROW EXECUTE FUNCTION guard_workstation_admission();
CREATE TRIGGER require_storage_for_public_upload BEFORE INSERT ON artifact_uploads
    FOR EACH ROW WHEN (NEW.attempt_id IS NULL) EXECUTE FUNCTION guard_workstation_admission();

REVOKE ALL ON FUNCTION report_workstation_storage(uuid,bigint),guard_workstation_admission(),storage_admission_open() FROM PUBLIC;
