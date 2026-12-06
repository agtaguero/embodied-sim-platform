CREATE OR REPLACE FUNCTION decide_workbench_registration(identity_issuer text, identity_subject text, selected_project text,
                                              target uuid, decision text) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE actor uuid; current_state text;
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
    IF NOT (decision='approved' AND current_state IN ('pending','rejected','revoked')
            OR decision='rejected' AND current_state='pending'
            OR decision='revoked' AND current_state='approved') THEN RETURN 'conflict'; END IF;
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
