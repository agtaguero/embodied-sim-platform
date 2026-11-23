-- Owner-authorized restores retain their original dataset IDs and sealed object revisions.
-- Only the offline importer receives INSERT on this relation.
CREATE TABLE restored_dataset_archives (
    project_id text NOT NULL CHECK (project_id = 'default'),
    dataset_id text NOT NULL CHECK (length(dataset_id) <= 160 AND dataset_id ~ '^dataset-[A-Za-z0-9_-]+$'),
    catalog_sha256 text NOT NULL CHECK (catalog_sha256 ~ '^[a-f0-9]{64}$'),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
    artifact_id uuid NOT NULL,
    revision bigint NOT NULL,
    revision_sha256 text NOT NULL CHECK (revision_sha256 ~ '^[a-f0-9]{64}$'),
    PRIMARY KEY (project_id, dataset_id),
    UNIQUE (project_id, artifact_id, revision),
    FOREIGN KEY (project_id, artifact_id, revision) REFERENCES artifact_revisions
);

CREATE FUNCTION check_restored_dataset_archive() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM artifact_revisions r JOIN artifact_uploads u ON u.id=r.upload_id
        WHERE (r.project_id,r.artifact_id,r.revision)=(NEW.project_id,NEW.artifact_id,NEW.revision)
          AND r.manifest_sha256=NEW.revision_sha256 AND u.state='COMMITTED'
          AND u.provenance_kind='IMPORT' AND u.actor_id='owner-catalog-migration'
          AND u.provenance->>'registered_id'=NEW.dataset_id
          AND u.provenance->>'source'='independent-owner-backup'
          AND u.provenance->>'source_sha256'=NEW.source_sha256
          AND u.request_key='owner-archive:' || NEW.dataset_id || ':' || NEW.catalog_sha256
          AND EXISTS (SELECT 1 FROM artifact_upload_files f WHERE f.upload_id=u.id
                      AND f.path='manifest.json' AND f.version_id IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'Dataset restore requires its verified operator import and frozen catalogue identity';
    END IF;
    IF EXISTS (SELECT 1 FROM domain_documents WHERE namespace='dataset-deletions'
               AND name=NEW.dataset_id || '.json')
       OR EXISTS (SELECT 1 FROM retained_domain_files WHERE project_id=NEW.project_id
                  AND starts_with(path,'datasets/' || NEW.dataset_id || '/')) THEN
        RAISE EXCEPTION 'The dataset ID is already retained or has a deletion record';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON restored_dataset_archives
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER verified_archive BEFORE INSERT ON restored_dataset_archives
    FOR EACH ROW EXECUTE FUNCTION check_restored_dataset_archive();
CREATE TRIGGER immutable_archive BEFORE UPDATE OR DELETE ON restored_dataset_archives
    FOR EACH ROW EXECUTE FUNCTION reject_retained_change('Restored dataset provenance is immutable');

CREATE OR REPLACE VIEW retained_domain_files AS
SELECT DISTINCT ON (b.project_id,b.path)
       b.project_id,b.path,b.artifact_id,b.revision,b.file_path,b.sha256,f.size_bytes
FROM (
    SELECT project_id,path,artifact_id,revision,file_path,sha256,2 AS priority FROM domain_artifact_paths
    UNION ALL
    SELECT h.project_id,h.legacy_path,h.artifact_id,h.revision,h.file_path,h.sha256,1
    FROM historical_artifact_refs h JOIN domain_authority a ON a.source_id=h.source_id
    UNION ALL
    SELECT a.project_id,'datasets/' || a.dataset_id || '/' || member.path,
           a.artifact_id,a.revision,member.path,member.sha256,0
    FROM restored_dataset_archives a JOIN artifact_revisions r USING (project_id,artifact_id,revision)
    JOIN artifact_upload_files member ON member.upload_id=r.upload_id
    WHERE member.version_id IS NOT NULL
      AND (member.path='manifest.json' OR starts_with(member.path,'episodes/'))
) b JOIN artifact_revisions r ON (r.project_id,r.artifact_id,r.revision)=(b.project_id,b.artifact_id,b.revision)
JOIN artifact_upload_files f ON f.upload_id=r.upload_id AND f.path=b.file_path AND f.sha256=b.sha256
WHERE NOT (split_part(b.path,'/',1)='datasets' AND EXISTS (
    SELECT 1 FROM domain_documents d WHERE d.namespace='dataset-deletions'
      AND d.name=split_part(b.path,'/',2)||'.json'
      AND convert_from(d.contents,'UTF8')::jsonb->>'status'='deleted'))
ORDER BY b.project_id,b.path,b.priority DESC;
