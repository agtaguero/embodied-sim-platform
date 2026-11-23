-- An in-flight write pins the ownership term. Extending its deadline by the
-- current holder needs no key change. Campaign and relinquish take FOR UPDATE
-- and therefore remain exclusive with every transaction using the old term.
CREATE OR REPLACE FUNCTION check_controller_term() RETURNS void LANGUAGE plpgsql
SET search_path TO sim_platform, pg_catalog AS $$
DECLARE
    expected_holder text := nullif(current_setting('sim_platform.controller_holder',true),'');
    expected_epoch text := nullif(current_setting('sim_platform.controller_epoch',true),'');
    lease controller_leases%ROWTYPE;
BEGIN
    IF expected_holder IS NULL AND expected_epoch IS NULL THEN RETURN; END IF;
    SELECT * INTO STRICT lease FROM controller_leases WHERE singleton FOR KEY SHARE;
    IF lease.holder IS DISTINCT FROM expected_holder::uuid
       OR lease.epoch IS DISTINCT FROM expected_epoch::bigint OR lease.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION USING ERRCODE='P0410', MESSAGE='CONTROLLER_TERM_LOST';
    END IF;
END $$;
