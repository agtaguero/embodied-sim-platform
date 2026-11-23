-- Keep the original subjects and account IDs for revoked memberships and audit.
-- A verified identity can bind a newly invited mailbox only after its prior
-- account was revoked. It may have just one active membership set per issuer.
ALTER TABLE invited_accounts DROP CONSTRAINT invited_accounts_issuer_subject_key;
CREATE UNIQUE INDEX invited_accounts_active_subject ON invited_accounts(issuer,subject)
    WHERE active AND subject IS NOT NULL;

CREATE OR REPLACE FUNCTION resolve_workbench_invite(identity_issuer text, identity_subject text, verified_email text)
RETURNS TABLE(account_id uuid,project_id text) LANGUAGE plpgsql SECURITY DEFINER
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
    RETURN QUERY SELECT m.account_id,m.project_id FROM invited_project_members m
        WHERE m.account_id=principal ORDER BY m.project_id;
END $$;
