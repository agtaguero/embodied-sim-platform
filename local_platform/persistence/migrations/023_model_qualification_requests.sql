CREATE TABLE sim_models.qualification_requests (
    key_sha256 text PRIMARY KEY,
    request_sha256 text NOT NULL,
    model_id text NOT NULL REFERENCES sim_models.models(id) DEFERRABLE INITIALLY DEFERRED,
    qualification_round integer NOT NULL CHECK (qualification_round > 0)
);
-- Domain snapshots copy these rows while the destination is IMPORTING.
-- Only the role allowed to transition that authority may perform the copy.
CREATE FUNCTION sim_models.guard_qualification_request_write() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, sim_platform AS $$
DECLARE authority_state text;
BEGIN
    SELECT state INTO STRICT authority_state FROM domain_authority WHERE singleton FOR SHARE;
    IF authority_state = 'ACTIVE' OR (
        authority_state = 'IMPORTING' AND TG_OP = 'INSERT'
        AND has_column_privilege('sim_platform.domain_authority', 'state', 'UPDATE')
    ) THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION USING ERRCODE = '55006', MESSAGE = 'Model qualification request writes are frozen';
END $$;
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON sim_models.qualification_requests
    FOR EACH STATEMENT EXECUTE FUNCTION sim_models.guard_qualification_request_write();
CREATE TRIGGER a_controller_term BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON sim_models.qualification_requests
    FOR EACH STATEMENT EXECUTE FUNCTION sim_platform.fence_controller_write();
