CREATE TABLE controller_leases (
    singleton boolean PRIMARY KEY CHECK (singleton),
    holder uuid,
    epoch bigint NOT NULL CHECK (epoch >= 0),
    expires_at timestamptz NOT NULL
);
INSERT INTO controller_leases VALUES (true, NULL, 0, '-infinity');

-- Untagged public requests and worker callbacks use their own task and attempt authority.
CREATE FUNCTION check_controller_term() RETURNS void LANGUAGE plpgsql
SET search_path TO sim_platform, pg_catalog AS $$
DECLARE
    expected_holder text := nullif(current_setting('sim_platform.controller_holder',true),'');
    expected_epoch text := nullif(current_setting('sim_platform.controller_epoch',true),'');
    lease controller_leases%ROWTYPE;
BEGIN
    IF expected_holder IS NULL AND expected_epoch IS NULL THEN RETURN; END IF;
    SELECT * INTO STRICT lease FROM controller_leases WHERE singleton FOR SHARE;
    IF lease.holder IS DISTINCT FROM expected_holder::uuid
       OR lease.epoch IS DISTINCT FROM expected_epoch::bigint OR lease.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION USING ERRCODE='P0410', MESSAGE='CONTROLLER_TERM_LOST';
    END IF;
END $$;

CREATE FUNCTION fence_controller_write() RETURNS trigger LANGUAGE plpgsql
SET search_path TO sim_platform, pg_catalog AS $$
BEGIN
    PERFORM check_controller_term();
    RETURN NULL;
END $$;

DO $$
DECLARE target record;
BEGIN
    FOR target IN SELECT schemaname,tablename FROM pg_catalog.pg_tables
        WHERE schemaname IN ('sim_platform','sim_runs','sim_protocols','sim_compositions','sim_models',
            'sim_model_registry','sim_external_validations','sim_assets','sim_resources','sim_batches')
        AND NOT (schemaname='sim_platform' AND tablename IN ('controller_leases','schema_migrations'))
    LOOP
        EXECUTE format('CREATE TRIGGER a_controller_term BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON %I.%I
            FOR EACH STATEMENT EXECUTE FUNCTION sim_platform.fence_controller_write()',target.schemaname,target.tablename);
    END LOOP;
END $$;
