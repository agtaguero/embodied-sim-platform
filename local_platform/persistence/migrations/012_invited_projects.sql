-- Invites are administrator-issued and keyed by the validated OIDC issuer.
-- The first verified mailbox login pins its immutable subject.
CREATE TABLE invited_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    issuer text NOT NULL,
    email text NOT NULL CHECK (email <> '' AND email = lower(email)),
    subject text CHECK (subject <> ''),
    active boolean NOT NULL DEFAULT true,
    UNIQUE(issuer,email),
    UNIQUE(issuer,subject)
);
CREATE TABLE invited_project_members (
    account_id uuid NOT NULL REFERENCES invited_accounts(id),
    project_id text NOT NULL CHECK (project_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    PRIMARY KEY(account_id,project_id)
);
CREATE TABLE workbench_access_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    subject_sha256 text NOT NULL CHECK (subject_sha256 ~ '^[a-f0-9]{64}$'),
    account_id uuid REFERENCES invited_accounts(id),
    project_id text NOT NULL,
    method text NOT NULL,
    operation text NOT NULL,
    status integer NOT NULL CHECK (status BETWEEN 100 AND 599)
);
CREATE INDEX workbench_access_history ON workbench_access_events(project_id,created_at,id);
CREATE FUNCTION resolve_workbench_invite(identity_issuer text, identity_subject text, verified_email text)
RETURNS TABLE(account_id uuid,project_id text) LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE principal uuid;
BEGIN
    IF identity_subject IS NULL OR identity_subject='' OR length(identity_subject)>512 THEN RETURN; END IF;
    SELECT i.id INTO principal FROM invited_accounts i
        WHERE i.issuer=identity_issuer AND i.subject=identity_subject AND i.active;
    IF principal IS NULL THEN
        UPDATE invited_accounts i SET subject=identity_subject
            WHERE i.issuer=identity_issuer AND i.email=lower(verified_email) AND i.active AND i.subject IS NULL
            RETURNING i.id INTO principal;
        IF principal IS NULL THEN
            -- Concurrent first requests may have waited for the original subject binding.
            SELECT i.id INTO principal FROM invited_accounts i
                WHERE i.issuer=identity_issuer AND i.subject=identity_subject AND i.active;
        END IF;
    END IF;
    RETURN QUERY SELECT m.account_id,m.project_id FROM invited_project_members m
        WHERE m.account_id=principal ORDER BY m.project_id;
END $$;
REVOKE ALL ON FUNCTION resolve_workbench_invite(text,text,text) FROM PUBLIC;
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON invited_accounts
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON invited_project_members
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT ON workbench_access_events
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
