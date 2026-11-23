-- Charge declared incoming bytes at admission. Retain discarded capacity until
-- the controller has checked the exact S3 versions after outstanding tickets expire.
CREATE TABLE project_object_quotas (
    project_id text PRIMARY KEY,
    max_upload_bytes bigint NOT NULL CHECK(max_upload_bytes>0),
    max_retained_bytes bigint NOT NULL CHECK(max_retained_bytes>=max_upload_bytes),
    charged_bytes bigint NOT NULL CHECK(charged_bytes>=0)
);
CREATE TABLE project_object_charges (
    upload_id uuid PRIMARY KEY REFERENCES artifact_uploads(id),
    project_id text NOT NULL REFERENCES project_object_quotas(project_id),
    bytes bigint NOT NULL CHECK(bytes>=0)
);
CREATE FUNCTION configure_project_object_quota(project text, upload_limit bigint, retained_limit bigint)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    LOCK TABLE artifact_uploads IN SHARE ROW EXCLUSIVE MODE;
    INSERT INTO project_object_quotas VALUES(project,upload_limit,retained_limit,0)
        ON CONFLICT(project_id) DO UPDATE SET max_upload_bytes=upload_limit,max_retained_bytes=retained_limit;
    INSERT INTO project_object_charges SELECT u.id,u.project_id,u.declared_bytes FROM artifact_uploads u
        WHERE u.project_id=project AND (u.state<>'DISCARDED' OR u.gc_checked_at IS NULL)
        ON CONFLICT(upload_id) DO NOTHING;
    UPDATE project_object_quotas SET charged_bytes=(SELECT coalesce(sum(c.bytes),0)
        FROM project_object_charges c WHERE c.project_id=project) WHERE project_id=project;
END $$;
REVOKE ALL ON FUNCTION configure_project_object_quota(text,bigint,bigint) FROM PUBLIC;

CREATE FUNCTION charge_project_upload() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE limits project_object_quotas;
BEGIN
    SELECT * INTO limits FROM project_object_quotas WHERE project_id=NEW.project_id FOR UPDATE;
    IF NOT FOUND THEN RETURN NEW; END IF;
    IF NEW.provenance_kind<>'ATTEMPT' AND NEW.declared_bytes>limits.max_upload_bytes THEN
        RAISE EXCEPTION USING ERRCODE='P0413', MESSAGE='PROJECT_UPLOAD_LIMIT';
    END IF;
    IF NEW.declared_bytes>limits.max_retained_bytes-limits.charged_bytes THEN
        RAISE EXCEPTION USING ERRCODE='P0429', MESSAGE='PROJECT_STORAGE_LIMIT';
    END IF;
    UPDATE project_object_quotas SET charged_bytes=charged_bytes+NEW.declared_bytes WHERE project_id=NEW.project_id;
    INSERT INTO project_object_charges VALUES(NEW.id,NEW.project_id,NEW.declared_bytes);
    RETURN NEW;
END $$;
CREATE TRIGGER charge_project_upload AFTER INSERT ON artifact_uploads
    FOR EACH ROW EXECUTE FUNCTION charge_project_upload();

CREATE FUNCTION release_project_upload() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE charge project_object_charges;
BEGIN
    DELETE FROM project_object_charges WHERE upload_id=NEW.id RETURNING * INTO charge;
    IF FOUND THEN
        UPDATE project_object_quotas SET charged_bytes=charged_bytes-charge.bytes WHERE project_id=charge.project_id;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER release_project_upload AFTER UPDATE OF gc_checked_at ON artifact_uploads
    FOR EACH ROW WHEN (NEW.state='DISCARDED' AND NEW.gc_checked_at IS NOT NULL) EXECUTE FUNCTION release_project_upload();
REVOKE ALL ON FUNCTION charge_project_upload(),release_project_upload() FROM PUBLIC;
