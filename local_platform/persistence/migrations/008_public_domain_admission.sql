-- API callers reserve only an unparented public input. Controller reservations retain
-- their original dispatch owner check and cannot be consumed through these commands.
CREATE FUNCTION stage_public_input(lane_name text, source text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE ticket uuid; seconds integer;
BEGIN
    IF lane_name !~ '^(domain:generation|task:[a-z][a-z0-9_.:-]{0,63})$'
       OR source !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' THEN
        RAISE EXCEPTION 'Invalid public staging identity';
    END IF;
    seconds := business_slots('default',1);
    INSERT INTO input_reservations(project_id,lane,source_id,deadline_at,uses_parent_slot)
        VALUES('default',lane_name,source,clock_timestamp()+make_interval(secs=>seconds),false)
        ON CONFLICT(project_id,lane,source_id) DO NOTHING RETURNING id INTO ticket;
    IF ticket IS NULL THEN RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='INPUT_STAGING_IN_PROGRESS'; END IF;
    RETURN ticket;
END $$;
CREATE FUNCTION consume_public_input(ticket uuid, project text, lane_name text, source text)
RETURNS SETOF timestamptz LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    DELETE FROM input_reservations WHERE id=ticket AND project_id=project AND project='default' AND lane=lane_name
        AND source_id=source AND parent_work_id IS NULL AND NOT uses_parent_slot AND deadline_at>clock_timestamp()
        RETURNING deadline_at;
$$;
CREATE FUNCTION release_public_input(ticket uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM input_reservations WHERE id=ticket AND project_id='default'
               AND parent_work_id IS NULL AND NOT uses_parent_slot FOR UPDATE) THEN
        PERFORM release_input_reservation(ticket);
    END IF;
END $$;
REVOKE ALL ON FUNCTION stage_public_input(text,text),consume_public_input(uuid,text,text,text),
    release_public_input(uuid) FROM PUBLIC;
-- Project relational job indexes inside the document transaction without granting a caller
-- direct update permission on those indexes.
ALTER FUNCTION project_generation_document() SECURITY DEFINER;
ALTER FUNCTION project_generation_document() SET search_path=pg_catalog,sim_platform,pg_temp;

-- A compatibility path identifies an exact file in a committed revision. Old migrated
-- bindings stay intact; a new publication can advance the path without rewriting history.
CREATE TABLE domain_artifact_paths (
    project_id text NOT NULL,
    path text NOT NULL,
    artifact_id uuid NOT NULL,
    revision bigint NOT NULL,
    file_path text NOT NULL,
    sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY(project_id,path),
    FOREIGN KEY(project_id,artifact_id,revision) REFERENCES artifact_revisions
);
CREATE VIEW retained_domain_files AS
SELECT DISTINCT ON (b.project_id,b.path) b.project_id,b.path,b.artifact_id,b.revision,b.file_path,b.sha256,f.size_bytes
FROM (
    SELECT project_id,path,artifact_id,revision,file_path,sha256,1 AS priority FROM domain_artifact_paths
    UNION ALL
    SELECT h.project_id,h.legacy_path,h.artifact_id,h.revision,h.file_path,h.sha256,0
    FROM historical_artifact_refs h JOIN domain_authority a ON a.source_id=h.source_id
) b JOIN artifact_revisions r ON (r.project_id,r.artifact_id,r.revision)=(b.project_id,b.artifact_id,b.revision)
JOIN artifact_upload_files f ON f.upload_id=r.upload_id AND f.path=b.file_path AND f.sha256=b.sha256
WHERE NOT (split_part(b.path,'/',1)='datasets' AND EXISTS (
    SELECT 1 FROM domain_documents d WHERE d.namespace='dataset-deletions'
      AND d.name=split_part(b.path,'/',2)||'.json'
      AND convert_from(d.contents,'UTF8')::jsonb->>'status'='deleted'))
ORDER BY b.project_id,b.path,b.priority DESC;

CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON domain_artifact_paths
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE FUNCTION bind_domain_artifact(project text, name text, artifact uuid, rev bigint, member text,
                                     checksum text, previous_artifact uuid, previous_revision bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE prior domain_artifact_paths; origin text;
BEGIN
    IF project <> 'default' OR length(name)>2048 OR name ~ '(^|/)[.]|//|/$' OR name LIKE '/%'
       OR position(chr(92) in name)>0 THEN RAISE EXCEPTION 'Invalid domain path'; END IF;
    SELECT u.provenance_kind INTO origin FROM artifact_revisions r
        JOIN artifact_uploads u ON u.id=r.upload_id JOIN artifact_upload_files f ON f.upload_id=u.id
        WHERE (r.project_id,r.artifact_id,r.revision)=(project,artifact,rev) AND u.state='COMMITTED'
        AND f.path=member AND f.sha256=checksum AND f.version_id IS NOT NULL
        AND (u.provenance_kind<>'ATTEMPT' OR EXISTS(SELECT 1 FROM publications p
            WHERE p.artifact_upload_id=u.id AND p.attempt_id=u.attempt_id));
    IF origin IS NULL OR (origin<>'ATTEMPT' AND name<>'resources/blobs/' || checksum) THEN
        RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='UNPUBLISHED_DOMAIN_ARTIFACT';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(project || '/' || name,8241));
    SELECT * INTO prior FROM domain_artifact_paths WHERE project_id=project AND path=name FOR UPDATE;
    IF FOUND THEN
        IF prior.sha256=checksum THEN RETURN; END IF;
        IF (prior.artifact_id,prior.revision) IS DISTINCT FROM (previous_artifact,previous_revision) THEN
            RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='DOMAIN_ARTIFACT_CHANGED';
        END IF;
        UPDATE domain_artifact_paths SET artifact_id=artifact,revision=rev,file_path=member,sha256=checksum
            WHERE project_id=project AND path=name;
    ELSE
        IF (previous_artifact IS NOT NULL OR previous_revision IS NOT NULL) AND NOT EXISTS (
            SELECT 1 FROM retained_domain_files WHERE project_id=project AND path=name
            AND artifact_id=previous_artifact AND revision=previous_revision) THEN
            RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='DOMAIN_ARTIFACT_CHANGED';
        END IF;
        INSERT INTO domain_artifact_paths VALUES(project,name,artifact,rev,member,checksum);
    END IF;
END $$;
REVOKE ALL ON FUNCTION bind_domain_artifact(text,text,uuid,bigint,text,text,uuid,bigint) FROM PUBLIC;

CREATE FUNCTION retire_resource_blob(project text, checksum text, artifact uuid, rev bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE name text := 'resources/blobs/' || checksum;
BEGIN
    IF project <> 'default' THEN RETURN false; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('resources',943));
    IF EXISTS(SELECT 1 FROM sim_resources.versions v,
              LATERAL jsonb_array_elements(v.document::jsonb #> '{data,files}') f WHERE f->>'sha256'=checksum)
       OR EXISTS(SELECT 1 FROM historical_artifact_refs h JOIN domain_authority a ON a.source_id=h.source_id
                 WHERE h.project_id=project AND h.legacy_path=name) THEN RETURN false; END IF;
    DELETE FROM domain_artifact_paths WHERE project_id=project AND path=name AND sha256=checksum
        AND artifact_id=artifact AND revision=rev;
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION retire_resource_blob(text,text,uuid,bigint) FROM PUBLIC;

CREATE TABLE generation_log_heads (
    job_id text PRIMARY KEY REFERENCES generation_jobs,
    last_cursor bigint NOT NULL CHECK(last_cursor>=0),
    bytes bigint NOT NULL CHECK(bytes>=0)
);
CREATE TABLE generation_log_lines (
    job_id text NOT NULL REFERENCES generation_log_heads,
    cursor bigint NOT NULL CHECK(cursor>0),
    record jsonb NOT NULL,
    PRIMARY KEY(job_id,cursor)
);
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON generation_log_heads
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON generation_log_lines
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();

-- A retry inherits only the original accepted episode member of its direct parent.
CREATE FUNCTION inherit_generation_member(job text, parent text, member text, expected_sha text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE source retained_domain_files; destination text;
BEGIN
    IF NOT EXISTS(SELECT 1 FROM generation_jobs WHERE job_id=job AND retry_of=parent)
       OR member ~ '(^|/)[.]|//|/$' OR member LIKE '/%' OR position(chr(92) in member)>0 THEN
        RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='INVALID_RETRY_INPUT';
    END IF;
    SELECT * INTO STRICT source FROM retained_domain_files WHERE project_id='default'
        AND path='generation/outputs/'||parent||'/'||member AND sha256=expected_sha;
    destination := 'generation/outputs/'||job||'/'||member;
    INSERT INTO domain_artifact_paths VALUES('default',destination,source.artifact_id,source.revision,
        source.file_path,source.sha256) ON CONFLICT(project_id,path) DO NOTHING;
    IF NOT EXISTS(SELECT 1 FROM domain_artifact_paths WHERE project_id='default' AND path=destination
        AND (artifact_id,revision,file_path,sha256)=(source.artifact_id,source.revision,source.file_path,expected_sha)) THEN
        RAISE EXCEPTION USING ERRCODE='P0409', MESSAGE='RETRY_INPUT_CHANGED';
    END IF;
END $$;
REVOKE ALL ON FUNCTION inherit_generation_member(text,text,text,text) FROM PUBLIC;

CREATE TABLE cluster_observations (
    namespace text PRIMARY KEY,
    inventory jsonb NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
