ALTER TABLE asset_inspection_requests DROP CONSTRAINT asset_inspection_requests_phase_check,
    ADD CHECK (phase IN ('QUEUED','ACTIVE','SUCCEEDED','FAILED','EXPIRED','CANCELLED'));
ALTER TABLE native_export_registrations DROP CONSTRAINT native_export_registrations_phase_check,
    ADD CHECK (phase IN ('QUEUED','ACTIVE','SUCCEEDED','FAILED','EXPIRED','CANCELLED'));

-- The phase triggers fence all child tasks and refund the parent queue allocation.
CREATE FUNCTION cancel_inspection_request(request_id text, resource text, version text, kind text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('resources',943));
    UPDATE asset_inspection_requests SET phase='CANCELLED',document=document ||
        jsonb_build_object('status','cancelled','finished_at',clock_timestamp())
    WHERE id=request_id AND version_id=version AND document#>>'{resource,resource_id}'=resource
      AND coalesce(document->>'inspection_type','asset')=kind AND phase IN ('QUEUED','ACTIVE');
    IF FOUND THEN
        DELETE FROM sim_resources.resource_external_references
        WHERE owner_kind='inspection_request' AND owner_id=request_id AND target_id=version;
    END IF;
END $$;

CREATE FUNCTION cancel_native_export(request_id text, job text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    UPDATE native_export_registrations SET phase='CANCELLED',error='成员已取消登记',error_status=409,
        finished_at=clock_timestamp() WHERE id=request_id AND job_id=job AND phase IN ('QUEUED','ACTIVE');
$$;
REVOKE ALL ON FUNCTION cancel_inspection_request(text,text,text,text),cancel_native_export(text,text) FROM PUBLIC;
