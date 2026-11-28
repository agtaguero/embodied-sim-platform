-- The owner is provisioned out of band against an already verified OIDC binding.
CREATE TABLE workbench_site_owner (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    account_id uuid NOT NULL REFERENCES invited_accounts(id),
    issuer text NOT NULL,
    subject text NOT NULL,
    appointed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE workbench_registrations (
    account_id uuid NOT NULL REFERENCES invited_accounts(id),
    project_id text NOT NULL CHECK (project_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    state text NOT NULL CHECK (state IN ('pending','approved','rejected','revoked')),
    PRIMARY KEY (account_id, project_id)
);

CREATE TABLE workbench_registration_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id uuid NOT NULL REFERENCES invited_accounts(id),
    account_id uuid NOT NULL REFERENCES invited_accounts(id),
    project_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('pending','approved','rejected','revoked')),
    FOREIGN KEY (account_id, project_id) REFERENCES workbench_registrations(account_id, project_id)
);
CREATE INDEX workbench_registration_by_project ON workbench_registrations(project_id,state,account_id);

CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON workbench_site_owner
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON workbench_registrations
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT ON workbench_registration_events
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();

CREATE FUNCTION workbench_owner_id(identity_issuer text, identity_subject text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT a.id FROM workbench_site_owner o JOIN invited_accounts a ON a.id=o.account_id
    WHERE a.active AND (o.issuer,o.subject)=(identity_issuer,identity_subject)
      AND (a.issuer,a.subject)=(o.issuer,o.subject)
$$;

CREATE FUNCTION workbench_registration_status(identity_issuer text, identity_subject text, selected_project text)
RETURNS TABLE(is_owner boolean, state text) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
    SELECT workbench_owner_id(identity_issuer,identity_subject) IS NOT NULL,
           (SELECT r.state FROM workbench_registrations r JOIN invited_accounts a ON a.id=r.account_id
            WHERE a.active AND (a.issuer,a.subject)=(identity_issuer,identity_subject)
              AND r.project_id=selected_project)
$$;

CREATE FUNCTION apply_workbench_registration(identity_issuer text, identity_subject text, verified_email text,
                                             selected_project text) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE principal uuid; current_state text;
BEGIN
    IF length(identity_subject) NOT BETWEEN 1 AND 512 OR length(verified_email) NOT BETWEEN 1 AND 320
        OR identity_subject IS NULL OR verified_email IS NULL THEN RETURN 'denied'; END IF;
    -- Never reactivate a disabled identity or claim an account by its mailbox.
    SELECT id INTO principal FROM invited_accounts
        WHERE (issuer,subject)=(identity_issuer,identity_subject) AND active FOR UPDATE;
    IF principal IS NULL THEN
        IF EXISTS (SELECT 1 FROM invited_accounts WHERE (issuer,subject)=(identity_issuer,identity_subject)
                   AND NOT active) THEN RETURN 'denied'; END IF;
        INSERT INTO invited_accounts(issuer,subject,email) VALUES(identity_issuer,identity_subject,lower(verified_email))
            ON CONFLICT DO NOTHING RETURNING id INTO principal;
        IF principal IS NULL THEN
            SELECT id INTO principal FROM invited_accounts WHERE active AND (issuer,subject)=(identity_issuer,identity_subject)
                FOR UPDATE;
        END IF;
    END IF;
    IF principal IS NULL THEN RETURN 'denied'; END IF;
    SELECT state INTO current_state FROM workbench_registrations
        WHERE account_id=principal AND project_id=selected_project;
    IF FOUND THEN RETURN current_state; END IF;
    IF EXISTS (SELECT 1 FROM invited_project_members WHERE account_id=principal AND project_id=selected_project)
        OR workbench_owner_id(identity_issuer,identity_subject) IS NOT NULL THEN RETURN 'already_bound'; END IF;
    INSERT INTO workbench_registrations VALUES(principal,selected_project,'pending');
    INSERT INTO workbench_registration_events(actor_id,account_id,project_id,state)
        VALUES(principal,principal,selected_project,'pending');
    RETURN 'pending';
END $$;

CREATE FUNCTION review_workbench_registrations(identity_issuer text, identity_subject text, selected_project text)
RETURNS TABLE(account_id uuid,email text,state text) LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
BEGIN
    IF workbench_owner_id(identity_issuer,identity_subject) IS NULL THEN
        RAISE insufficient_privilege USING MESSAGE='Site owner required';
    END IF;
    RETURN QUERY SELECT r.account_id,a.email,r.state FROM workbench_registrations r
        JOIN invited_accounts a ON a.id=r.account_id WHERE r.project_id=selected_project AND a.active
        ORDER BY (r.state='pending') DESC, a.email, r.account_id;
END $$;

CREATE FUNCTION decide_workbench_registration(identity_issuer text, identity_subject text, selected_project text,
                                              target uuid, decision text) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE actor uuid; current_state text; required_state text;
BEGIN
    SELECT a.id INTO actor FROM workbench_site_owner o JOIN invited_accounts a ON a.id=o.account_id
        WHERE a.active AND (o.issuer,o.subject)=(identity_issuer,identity_subject)
          AND (a.issuer,a.subject)=(o.issuer,o.subject) FOR SHARE OF a,o;
    IF actor IS NULL OR actor=target THEN RETURN 'denied'; END IF;
    IF decision NOT IN ('approved','rejected','revoked') OR decision IS NULL THEN RETURN 'conflict'; END IF;
    PERFORM 1 FROM invited_accounts WHERE id=target AND active FOR UPDATE;
    IF NOT FOUND THEN RETURN 'missing'; END IF;
    SELECT state INTO current_state FROM workbench_registrations
        WHERE account_id=target AND project_id=selected_project FOR UPDATE;
    IF NOT FOUND THEN RETURN 'missing'; END IF;
    IF current_state=decision THEN RETURN current_state; END IF;
    required_state := CASE WHEN decision='revoked' THEN 'approved' ELSE 'pending' END;
    IF current_state<>required_state THEN RETURN 'conflict'; END IF;
    IF decision='approved' THEN
        INSERT INTO invited_project_members(account_id,project_id,access_mode) VALUES(target,selected_project,'member')
            ON CONFLICT DO NOTHING;
        IF NOT FOUND THEN RETURN 'conflict'; END IF;
    ELSIF decision='revoked' THEN
        DELETE FROM invited_project_members WHERE account_id=target AND project_id=selected_project AND access_mode='member';
        IF NOT FOUND THEN RETURN 'conflict'; END IF;
    END IF;
    UPDATE workbench_registrations SET state=decision WHERE account_id=target AND project_id=selected_project;
    INSERT INTO workbench_registration_events(actor_id,account_id,project_id,state)
        VALUES(actor,target,selected_project,decision);
    RETURN decision;
END $$;

REVOKE ALL ON FUNCTION workbench_owner_id(text,text), workbench_registration_status(text,text,text),
    apply_workbench_registration(text,text,text,text), review_workbench_registrations(text,text,text),
    decide_workbench_registration(text,text,text,uuid,text) FROM PUBLIC;
