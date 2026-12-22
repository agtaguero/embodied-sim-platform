-- A persisted heartbeat cannot attest the mount after a PostgreSQL restart.
-- Leave the observation intact for frozen backup evidence and replace only the admission check.
CREATE OR REPLACE FUNCTION storage_admission_open() RETURNS boolean
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT NOT EXISTS (
        SELECT FROM workstation_storage_guard WHERE
          observed_uuid IS DISTINCT FROM expected_uuid OR available_bytes IS NULL OR available_bytes < stop_bytes
          OR observed_at IS NULL OR observed_at < pg_postmaster_start_time() OR observed_at > clock_timestamp()
          OR observed_at + make_interval(secs => heartbeat_seconds) <= clock_timestamp()
    );
$$;
