-- Historical project links retain their existing permissions. The legacy
-- two-column resolver must never return restricted links to an older gateway.
ALTER TABLE invited_project_members ADD COLUMN access_mode text NOT NULL DEFAULT 'member'
    CHECK (access_mode IN ('member', 'session_only'));

CREATE FUNCTION resolve_workbench_access(identity_issuer text, identity_subject text, verified_email text)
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
    RETURN QUERY SELECT m.account_id,m.project_id,m.access_mode FROM invited_project_members m
        JOIN invited_accounts i ON i.id=m.account_id
        WHERE m.account_id=principal AND (m.access_mode='member' OR i.email=lower(verified_email))
        ORDER BY m.project_id;
END $$;
REVOKE ALL ON FUNCTION resolve_workbench_access(text,text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION resolve_workbench_invite(identity_issuer text, identity_subject text, verified_email text)
RETURNS TABLE(account_id uuid, project_id text) LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT r.account_id,r.project_id FROM resolve_workbench_access($1,$2,$3) r WHERE r.access_mode='member'
$$;

-- Preserve the administrator's existing resolver grants across a rolling upgrade.
DO $$
DECLARE gateway name;
BEGIN
    FOR gateway IN
        SELECT pg_get_userbyid(a.grantee) FROM pg_proc p, aclexplode(p.proacl) a
        WHERE p.oid='resolve_workbench_invite(text,text,text)'::regprocedure
          AND a.privilege_type='EXECUTE' AND a.grantee NOT IN (0,p.proowner)
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION resolve_workbench_access(text,text,text) TO %I',gateway);
    END LOOP;
END $$;
