ALTER TABLE invited_project_members DROP CONSTRAINT invited_project_members_access_mode_check;
ALTER TABLE invited_project_members
    ADD COLUMN trial_expires_at timestamptz,
    ADD CONSTRAINT invited_project_members_access_mode_check CHECK (
        (access_mode IN ('member', 'session_only') AND trial_expires_at IS NULL)
        OR (access_mode = 'trial_read_only' AND trial_expires_at IS NOT NULL AND isfinite(trial_expires_at))
    );

ALTER TABLE workbench_access_events ADD COLUMN trial_expires_at timestamptz;

-- Preserve the verified mailbox requirement and the older resolver's member-only
-- contract. An elapsed trial resolves to the account's original session scope.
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
        CASE WHEN m.access_mode='trial_read_only' AND m.trial_expires_at <= statement_timestamp()
             THEN 'session_only' ELSE m.access_mode END
        FROM invited_project_members m JOIN invited_accounts i ON i.id=m.account_id
        WHERE m.account_id=principal AND (m.access_mode='member' OR i.email=lower(verified_email))
        ORDER BY m.project_id;
END $$;
