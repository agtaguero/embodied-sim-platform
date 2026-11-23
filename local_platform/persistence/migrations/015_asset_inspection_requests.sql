CREATE TABLE asset_inspection_requests (
    id text PRIMARY KEY,
    version_id text NOT NULL REFERENCES sim_resources.versions(id) ON DELETE CASCADE,
    request_sha text NOT NULL,
    profile_sha text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    phase text NOT NULL DEFAULT 'QUEUED' CHECK (phase IN ('QUEUED','ACTIVE','SUCCEEDED','FAILED','EXPIRED')),
    document jsonb NOT NULL
);
CREATE INDEX inspection_requests_by_version ON asset_inspection_requests(version_id,created_at DESC);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON asset_inspection_requests
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();

CREATE FUNCTION project_asset_inspection() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' OR NEW.phase IS DISTINCT FROM OLD.phase THEN
        PERFORM sync_business_work('asset-inspection',NEW.id,NEW.phase);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER queue_inspection AFTER INSERT OR UPDATE OF phase ON asset_inspection_requests
    FOR EACH ROW EXECUTE FUNCTION project_asset_inspection();

CREATE OR REPLACE FUNCTION expire_business_source(candidate uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE item business_work;
BEGIN
    SELECT * INTO item FROM business_work WHERE id=candidate;
    IF item.lane='asset-inspection' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('resources',943));
        PERFORM 1 FROM asset_inspection_requests WHERE id=item.source_id FOR UPDATE;
    ELSIF item.lane='capture' THEN
        PERFORM 1 FROM capture_requests WHERE id=item.source_id FOR UPDATE;
    ELSE
        RETURN expire_domain_business_source(candidate);
    END IF;
    SELECT * INTO item FROM business_work WHERE id=candidate AND state IN ('QUEUED','DISPATCHED','ACTIVE')
        AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS(
        SELECT 1 FROM input_reservations WHERE parent_work_id=candidate AND uses_parent_slot)) FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=item.id AND uses_parent_slot;
    IF item.lane='asset-inspection' THEN
        UPDATE asset_inspection_requests SET phase='EXPIRED', document=document ||
            jsonb_build_object('status','expired','error','QUEUE_DEADLINE','finished_at',clock_timestamp())
            WHERE id=item.source_id;
        DELETE FROM sim_resources.resource_external_references
            WHERE owner_kind='inspection_request' AND owner_id=item.source_id;
    ELSE
        UPDATE capture_requests SET phase='EXPIRED',error_status=409,error_detail='QUEUE_DEADLINE'
            WHERE id=item.source_id;
    END IF;
    RETURN true;
END $$;
