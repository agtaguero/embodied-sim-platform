-- A retry reuses its terminal task. Reject the transition inside the same
-- transaction as the quota increments, without blocking cancellation or reads.
CREATE TRIGGER require_storage_for_retry BEFORE UPDATE OF status ON tasks
    FOR EACH ROW WHEN (NEW.status = 'QUEUED' AND OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION guard_workstation_admission();
