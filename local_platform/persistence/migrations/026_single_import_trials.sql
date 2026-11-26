-- Give a session-only binding one bounded import without granting member access.
ALTER TABLE invited_project_members DROP CONSTRAINT invited_project_members_access_mode_check;
ALTER TABLE invited_project_members
    ADD COLUMN trial_import_key_sha256 text,
    ADD COLUMN trial_import_archive_sha256 text,
    ADD COLUMN trial_import_request_id uuid,
    ADD CONSTRAINT invited_project_members_access_mode_check CHECK (
        ((access_mode IN ('member', 'session_only') AND trial_expires_at IS NULL)
         OR (access_mode IN ('trial_read_only', 'trial_dataset_import')
             AND trial_expires_at IS NOT NULL AND isfinite(trial_expires_at)))
        AND ((trial_import_key_sha256 IS NULL AND trial_import_archive_sha256 IS NULL AND trial_import_request_id IS NULL)
             OR (access_mode='trial_dataset_import' AND trial_import_key_sha256 IS NOT NULL
                 AND trial_import_archive_sha256 IS NOT NULL AND trial_import_request_id IS NOT NULL
                 AND trial_import_key_sha256 ~ '^[0-9a-f]{64}$' AND trial_import_archive_sha256 ~ '^[0-9a-f]{64}$'))
    );

ALTER TABLE workbench_access_events ADD COLUMN trial_import_id text
    CHECK (trial_import_id ~ '^import-[0-9a-f]{64}$');

CREATE OR REPLACE FUNCTION resolve_workbench_access(identity_issuer text, identity_subject text, verified_email text)
RETURNS TABLE(account_id uuid, project_id text, access_mode text) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE principal uuid; conflicted text;
BEGIN
    IF identity_subject IS NULL OR identity_subject='' OR length(identity_subject)>512 THEN RETURN; END IF;
    SELECT i.id INTO principal FROM invited_accounts i
        WHERE i.issuer=identity_issuer AND i.subject=identity_subject AND i.active;
    IF principal IS NULL THEN
        BEGIN
            UPDATE invited_accounts i SET subject=identity_subject
                WHERE i.issuer=identity_issuer AND i.email=lower(verified_email) AND i.active AND i.subject IS NULL
                RETURNING i.id INTO principal;
        EXCEPTION WHEN unique_violation THEN
            GET STACKED DIAGNOSTICS conflicted=CONSTRAINT_NAME;
            IF conflicted IS DISTINCT FROM 'invited_accounts_active_subject' THEN RAISE; END IF;
        END;
        IF principal IS NULL THEN
            SELECT i.id INTO principal FROM invited_accounts i
                WHERE i.issuer=identity_issuer AND i.subject=identity_subject AND i.active;
        END IF;
    END IF;
    RETURN QUERY SELECT m.account_id,m.project_id,
        CASE WHEN m.access_mode IN ('trial_read_only', 'trial_dataset_import') AND m.trial_expires_at <= statement_timestamp()
             THEN 'session_only' ELSE m.access_mode END
        FROM invited_project_members m JOIN invited_accounts i ON i.id=m.account_id
        WHERE m.account_id=principal AND (m.access_mode='member' OR i.email=lower(verified_email))
        ORDER BY m.project_id;
END $$;

-- The gateway sees only the selected grant and its public import receipt. It
-- cannot read or change membership rows directly.
CREATE FUNCTION workbench_import_trial_scope(principal uuid, selected_project text)
RETURNS TABLE(deadline timestamptz, import_id text) LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT m.trial_expires_at,'import-' || m.trial_import_key_sha256
    FROM invited_project_members m JOIN invited_accounts i ON i.id=m.account_id
    WHERE m.account_id=principal AND m.project_id=selected_project AND i.active
      AND m.access_mode='trial_dataset_import' AND m.trial_expires_at > statement_timestamp()
$$;
REVOKE ALL ON FUNCTION workbench_import_trial_scope(uuid,text) FROM PUBLIC;

CREATE FUNCTION admit_workbench_import_trial(
    principal uuid, identity_issuer text, identity_subject text, verified_email text,
    selected_project text, expected_deadline timestamptz, upload_key_sha text, archive_sha text, receipt uuid
) RETURNS TABLE(decision text, request_id uuid) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE grant_row invited_project_members;
BEGIN
    -- Match the admin command's lock order. Recheck the identity, scope and
    -- generation after the body has arrived and after waiting for the locks.
    PERFORM 1 FROM invited_accounts i
        WHERE i.id=principal AND i.issuer=identity_issuer AND i.subject=identity_subject
          AND i.email=lower(verified_email) AND i.active FOR SHARE;
    IF NOT FOUND THEN RETURN QUERY SELECT 'inactive'::text,NULL::uuid; RETURN; END IF;
    SELECT m.* INTO grant_row FROM invited_project_members m
        WHERE m.account_id=principal AND m.project_id=selected_project FOR UPDATE;
    IF NOT FOUND OR grant_row.access_mode<>'trial_dataset_import'
        OR grant_row.trial_expires_at IS DISTINCT FROM expected_deadline
        OR grant_row.trial_expires_at <= clock_timestamp()
    THEN RETURN QUERY SELECT 'inactive'::text,NULL::uuid; RETURN; END IF;

    IF grant_row.trial_import_request_id IS NOT NULL THEN
        IF grant_row.trial_import_key_sha256=upload_key_sha AND grant_row.trial_import_archive_sha256=archive_sha THEN
            RETURN QUERY SELECT 'replay'::text,grant_row.trial_import_request_id;
        ELSE
            RETURN QUERY SELECT 'different'::text,NULL::uuid;
        END IF;
        RETURN;
    END IF;
    IF upload_key_sha IS NULL OR archive_sha IS NULL OR receipt IS NULL
        OR upload_key_sha !~ '^[0-9a-f]{64}$' OR archive_sha !~ '^[0-9a-f]{64}$'
    THEN RAISE EXCEPTION 'Expected one valid reserved upload'; END IF;

    UPDATE invited_project_members SET trial_import_key_sha256=upload_key_sha,
        trial_import_archive_sha256=archive_sha,trial_import_request_id=receipt
        WHERE account_id=principal AND project_id=selected_project;
    INSERT INTO workbench_access_events
        (subject_sha256,account_id,project_id,method,operation,status,request_id,trial_expires_at,trial_import_id)
    VALUES(encode(sha256(convert_to(identity_issuer,'UTF8') || decode('00','hex') ||
                         convert_to(identity_subject,'UTF8')),'hex'),
           principal,selected_project,'POST','trial-dataset-import',102,receipt,expected_deadline,'import-' || upload_key_sha);
    RETURN QUERY SELECT 'admitted'::text,receipt;
END $$;
REVOKE ALL ON FUNCTION admit_workbench_import_trial(uuid,text,text,text,text,timestamptz,text,text,uuid) FROM PUBLIC;

DO $$
DECLARE gateway name;
BEGIN
    FOR gateway IN
        SELECT pg_get_userbyid(a.grantee) FROM pg_proc p, aclexplode(p.proacl) a
        WHERE p.oid='resolve_workbench_access(text,text,text)'::regprocedure
          AND a.privilege_type='EXECUTE' AND a.grantee NOT IN (0,p.proowner)
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION workbench_import_trial_scope(uuid,text) TO %I',gateway);
        EXECUTE format('GRANT EXECUTE ON FUNCTION admit_workbench_import_trial(uuid,text,text,text,text,timestamptz,text,text,uuid) TO %I',gateway);
    END LOOP;
END $$;
