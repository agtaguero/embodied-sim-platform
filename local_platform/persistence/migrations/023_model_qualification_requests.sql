CREATE TABLE sim_models.qualification_requests (
    key_sha256 text PRIMARY KEY,
    request_sha256 text NOT NULL,
    model_id text NOT NULL REFERENCES sim_models.models(id) DEFERRABLE INITIALLY DEFERRED,
    qualification_round integer NOT NULL CHECK (qualification_round > 0)
);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON sim_models.qualification_requests
    FOR EACH STATEMENT EXECUTE FUNCTION sim_platform.guard_remote_authority();
CREATE TRIGGER a_controller_term BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON sim_models.qualification_requests
    FOR EACH STATEMENT EXECUTE FUNCTION sim_platform.fence_controller_write();
