"""Database privileges and administrator-issued project memberships."""

from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from psycopg import Error, sql
from psycopg.errors import UniqueViolation

from local_platform.persistence.postgres import connect, require_schema


def grant_gateway(credential, role, *, registration=False):
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db, scope="identity")
        for privilege in (
            "USAGE ON SCHEMA sim_platform",
            "EXECUTE ON FUNCTION resolve_workbench_invite(text,text,text)",
            "EXECUTE ON FUNCTION resolve_workbench_access(text,text,text)",
            "EXECUTE ON FUNCTION workbench_import_trial_scope(uuid,text)",
            "EXECUTE ON FUNCTION admit_workbench_import_trial(uuid,text,text,text,text,timestamptz,text,text,uuid)",
            "INSERT(subject_sha256,account_id,project_id,method,operation,status) ON workbench_access_events",
            "USAGE ON SEQUENCE workbench_access_events_id_seq",
            "SELECT(singleton,state),UPDATE(singleton) ON domain_authority",
        ):
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))
        if registration:
            db.execute(sql.SQL("""GRANT EXECUTE ON FUNCTION workbench_registration_status(text,text,text),
                apply_workbench_registration(text,text,text,text), review_workbench_registrations(text,text,text),
                decide_workbench_registration(text,text,text,uuid,text) TO {}""").format(sql.Identifier(role)))


def invite(credential, issuer, email, projects):
    with connect(credential) as db, db.transaction():
        require_schema(db, scope="identity")
        try:
            account = db.execute(
                """INSERT INTO invited_accounts(issuer,email) VALUES(%s,lower(%s))
                   ON CONFLICT(issuer,email) DO UPDATE SET active=true RETURNING id""",
                (issuer, email),
            ).fetchone()[0]
        except UniqueViolation as error:
            if error.diag.constraint_name != "invited_accounts_active_subject":
                raise
            raise ValueError("This issuer subject already has an active invitation under another mailbox") from None
        if db.execute("SELECT 1 FROM invited_project_members WHERE account_id=%s AND access_mode<>'member'",
                      (account,)).fetchone():
            raise ValueError("A restricted binding cannot be replaced by an ordinary invitation")
        db.execute("DELETE FROM invited_project_members WHERE account_id=%s", (account,))
        for project in sorted(set(projects)):
            db.execute("INSERT INTO invited_project_members(account_id,project_id) VALUES(%s,%s)", (account, project))
        return account


def _read_verified_callback(path):
    path = Path(path)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(folder)
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ValueError("Expected the operator's private callback directory")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 8192):
                raise ValueError("Expected a private verified callback file")
            return json.loads(stream.read(8193))
    finally:
        os.close(folder)


def bootstrap_site_owner(credential, *, authority, verified_callback):
    observed = _read_verified_callback(verified_callback)
    fields = {"issuer", "subject", "verified_email", "project"}
    if (not isinstance(observed, dict) or observed.keys() != fields
            or not all(isinstance(value, str) and value and "\x00" not in value for value in observed.values())):
        raise ValueError("Expected one verified owner binding")
    with connect(credential) as db, db.transaction():
        require_schema(db, scope="identity")
        instance = db.execute("SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
        if instance != (str(authority), "ACTIVE"):
            raise ValueError("Expected the selected active identity directory")
        account = db.execute(
            """SELECT a.id FROM invited_accounts a JOIN invited_project_members m ON a.id=m.account_id
               WHERE a.active AND a.issuer=%s AND a.subject=%s AND a.email=lower(%s) AND m.project_id=%s
               FOR SHARE OF a,m""",
            (observed["issuer"], observed["subject"], observed["verified_email"], observed["project"]),
        ).fetchone()
        if account is None:
            raise ValueError("Expected the previously verified project binding")
        expected = (account[0], observed["issuer"], observed["subject"])
        db.execute("""INSERT INTO workbench_site_owner(account_id,issuer,subject) VALUES(%s,%s,%s)
                      ON CONFLICT(singleton) DO NOTHING""", expected)
        if db.execute("SELECT account_id,issuer,subject FROM workbench_site_owner WHERE singleton").fetchone() != expected:
            raise ValueError("A different site owner is already provisioned")


def bind_session_only(credential, *, authority, issuer, email, project, verified_callback):
    """Consume the operator's private, verified callback observation without replaying OIDC."""
    observed = _read_verified_callback(verified_callback)
    if not isinstance(observed, dict):
        raise ValueError("Expected one verified callback")
    subject = observed.get("subject")
    if (not isinstance(subject, str) or not 0 < len(subject) <= 512 or "\x00" in subject
            or observed != dict(project=project, issuer=issuer, verified_email=email, subject=subject)):
        raise ValueError("Verified callback does not match the authorized identity and project")
    with connect(credential) as db, db.transaction():
        require_schema(db, scope="identity")
        target = db.execute("SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
        if target != (str(authority), "ACTIVE"):
            raise ValueError("Expected the selected active invitation directory")
        # The same concurrent binding can encounter either unique index.
        # On conflict, accept only the exact verified account and project below.
        row = db.execute(
            """INSERT INTO invited_accounts(issuer,email,subject) VALUES(%s,lower(%s),%s)
               ON CONFLICT DO NOTHING RETURNING id""", (issuer, email, subject)
        ).fetchone()
        if row is None:
            existing = db.execute(
                "SELECT id,active,subject FROM invited_accounts WHERE issuer=%s AND email=lower(%s) FOR UPDATE",
                (issuer, email),
            ).fetchone()
            if not existing or existing[1:] != (True, subject):
                raise ValueError("An existing invitation differs from the single authorized binding")
            links = db.execute(
                "SELECT project_id,access_mode FROM invited_project_members WHERE account_id=%s",
                (existing[0],),
            ).fetchall()
            if links != [(project, "session_only")]:
                raise ValueError("An existing invitation differs from the single authorized binding")
            return existing[0]
        account = row[0]
        db.execute(
            "INSERT INTO invited_project_members(account_id,project_id,access_mode) VALUES(%s,%s,'session_only')",
            (account, project),
        )
        db.execute(
            """INSERT INTO workbench_access_events(subject_sha256,account_id,project_id,method,operation,status)
               VALUES(%s,%s,%s,'ADMIN','session-only-bind',201)""",
            (sha256((issuer + "\0" + subject).encode()).hexdigest(), account, project),
        )
        return account


def set_read_only_trial(credential, *, authority, issuer, email, project, expires_at, start):
    return _set_trial(credential, authority=authority, issuer=issuer, email=email, project=project,
                      expires_at=expires_at, start=start, mode="trial_read_only")


def set_import_trial(credential, *, authority, issuer, email, project, expires_at, start):
    return _set_trial(credential, authority=authority, issuer=issuer, email=email, project=project,
                      expires_at=expires_at, start=start, mode="trial_dataset_import")


def set_workbench_member(credential, *, authority, issuer, email, project, enable):
    """Change the scope of one audited session binding without changing its identity."""
    old_mode, new_mode = ("session_only", "member") if enable else ("member", "session_only")
    operation = "workbench-member-enable" if enable else "workbench-member-revert"
    with connect(credential) as db, db.transaction():
        require_schema(db, scope="identity")
        account, subject, link = _locked_binding(db, authority, issuer, email, project, {"session_only", "member"})
        subject_hash = sha256((issuer + "\0" + subject).encode()).hexdigest()
        events = [row[0] for row in db.execute(
            """SELECT operation FROM workbench_access_events
               WHERE account_id=%s AND project_id=%s AND subject_sha256=%s AND method='ADMIN'
                 AND ((operation='session-only-bind' AND status=201)
                   OR (operation='workbench-member-enable' AND status=201)
                   OR (operation='workbench-member-revert' AND status=200))
               ORDER BY id""", (account, project, subject_hash),
        )]
        if not events or events[0] != "session-only-bind":
            raise ValueError("The audited session-only binding is missing")
        mode = link[1]
        if mode == new_mode and events[-1] == operation:
            return False
        last_mode = "member" if events[-1] == "workbench-member-enable" else "session_only"
        if mode != old_mode or mode != last_mode:
            raise ValueError("Current project scope differs from the audited binding")
        db.execute("UPDATE invited_project_members SET access_mode=%s WHERE account_id=%s AND project_id=%s",
                   (new_mode, account, project))
        db.execute(
            """INSERT INTO workbench_access_events
                (subject_sha256,account_id,project_id,method,operation,status)
                VALUES(%s,%s,%s,'ADMIN',%s,%s)""",
            (subject_hash, account, project, operation, 201 if enable else 200),
        )
        return True


def _locked_binding(db, authority, issuer, email, project, modes):
    active = db.execute("SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
    if active != (str(authority), "ACTIVE"):
        raise ValueError("Expected the selected active invitation directory")
    principal = db.execute(
        """SELECT id,subject FROM invited_accounts
            WHERE issuer=%s AND email=lower(%s) AND active AND subject IS NOT NULL FOR UPDATE""",
        (issuer, email),
    ).fetchone()
    if not principal:
        raise ValueError("Expected an active, verified account binding")
    account, subject = principal
    links = db.execute(
        """SELECT project_id,access_mode,trial_expires_at,trial_import_key_sha256 FROM invited_project_members
           WHERE account_id=%s FOR UPDATE""", (account,),
    ).fetchall()
    if len(links) != 1 or links[0][0] != project or links[0][1] not in modes:
        raise ValueError("Expected a binding with the required scope in exactly the selected project")
    return account, subject, links[0]


def _set_trial(credential, *, authority, issuer, email, project, expires_at, start, mode):
    """Change one previously verified binding and its audit together."""
    if expires_at.utcoffset() is None:
        raise ValueError("The trial deadline requires an explicit timezone")
    event = {"trial_read_only": "trial-read-only", "trial_dataset_import": "trial-import"}[mode]
    operation = event + ("-start" if start else "-end")
    with connect(credential) as db, db.transaction():
        require_schema(db, scope="identity")
        account, subject, (_, current_mode, current_deadline, upload_key) = _locked_binding(
            db, authority, issuer, email, project, {"session_only", mode}
        )
        subject_hash = sha256((issuer + "\0" + subject).encode()).hexdigest()
        events = db.execute(
            """SELECT operation FROM workbench_access_events
                WHERE account_id=%s AND project_id=%s AND subject_sha256=%s AND method='ADMIN'
                  AND ((operation='session-only-bind' AND status=201) OR trial_expires_at=%s)""",
            (account, project, subject_hash, expires_at),
        ).fetchall()
        known = {event for (event,) in events}
        if "session-only-bind" not in known:
            raise ValueError("The audited session-only binding is missing")
        if start:
            now = db.execute("SELECT clock_timestamp()").fetchone()[0]
            if expires_at <= now:
                raise ValueError("The trial deadline has passed")
            if mode == "trial_dataset_import" and expires_at > now + timedelta(minutes=15):
                raise ValueError("The import trial may last at most 15 minutes")
            if current_mode == mode and current_deadline == expires_at and operation in known:
                return False
            if current_mode != "session_only" or operation in known:
                raise ValueError("End the current trial and use a new deadline")
        elif current_mode == "session_only" and operation in known:
            return False
        elif current_mode != mode or current_deadline != expires_at:
            raise ValueError("The deadline does not identify the current trial")
        db.execute(
            """UPDATE invited_project_members SET access_mode=%s,trial_expires_at=%s,trial_import_key_sha256=NULL,
                    trial_import_archive_sha256=NULL,trial_import_request_id=NULL
                WHERE account_id=%s AND project_id=%s""",
            (mode if start else "session_only", expires_at if start else None, account, project),
        )
        db.execute(
            """INSERT INTO workbench_access_events
                (subject_sha256,account_id,project_id,method,operation,status,trial_expires_at,trial_import_id)
                VALUES(%s,%s,%s,'ADMIN',%s,%s,%s,%s)""",
            (subject_hash, account, project, operation, 201 if start else 200, expires_at,
             "import-" + upload_key if upload_key else None),
        )
        return True


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant")
    grant.add_argument("role")
    grant.add_argument("--registration", action="store_true")
    site_owner = commands.add_parser("bootstrap-site-owner")
    site_owner.add_argument("--authority", required=True)
    site_owner.add_argument("--verified-callback-file", type=Path, required=True)
    members = commands.add_parser("invite")
    members.add_argument("--issuer", required=True)
    members.add_argument("--email", required=True)
    members.add_argument("--project", action="append", required=True)
    binding = commands.add_parser("bind-session-only")
    binding.add_argument("--authority", required=True)
    binding.add_argument("--issuer", required=True)
    binding.add_argument("--email", required=True)
    binding.add_argument("--project", required=True)
    binding.add_argument("--verified-callback-file", type=Path, required=True)
    trial_commands = {
        "start-read-only-trial": set_read_only_trial, "end-read-only-trial": set_read_only_trial,
        "start-import-trial": set_import_trial, "end-import-trial": set_import_trial,
    }
    for command in trial_commands:
        trial = commands.add_parser(command)
        trial.add_argument("--authority", required=True)
        trial.add_argument("--issuer", required=True)
        trial.add_argument("--email", required=True)
        trial.add_argument("--project", required=True)
        trial.add_argument("--expires-at", required=True, help="Match the trial deadline with an ISO 8601 timezone")
    workbench_commands = {"enable-workbench-member": True, "revert-workbench-member": False}
    for command in workbench_commands:
        member = commands.add_parser(command)
        member.add_argument("--authority", required=True)
        member.add_argument("--issuer", required=True)
        member.add_argument("--email", required=True)
        member.add_argument("--project", required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--issuer", required=True)
    revoke.add_argument("--email", required=True)
    args = parser.parse_args()
    if args.command == "grant":
        grant_gateway(args.credential_file, args.role, registration=args.registration)
    elif args.command == "bootstrap-site-owner":
        try:
            bootstrap_site_owner(args.credential_file, authority=args.authority,
                                 verified_callback=args.verified_callback_file)
        except (Error, OSError, ValueError, RuntimeError) as error:
            parser.exit(1, f"Site owner binding rejected ({type(error).__name__}).\n")
        print("Site owner binding verified.")
    elif args.command == "invite":
        invite(args.credential_file, args.issuer, args.email, args.project)
    elif args.command == "bind-session-only":
        try:
            bind_session_only(args.credential_file, authority=args.authority, issuer=args.issuer,
                              email=args.email, project=args.project, verified_callback=args.verified_callback_file)
        except (Error, OSError, ValueError, RuntimeError) as error:
            # Database diagnostics can contain a row or identity. Only the error class is safe to print.
            parser.exit(1, f"Session-only binding rejected ({type(error).__name__}).\n")
        print("Session-only binding verified.")
    elif args.command in trial_commands:
        action = trial_commands[args.command]
        label = "Import trial" if action is set_import_trial else "Read-only trial"
        try:
            value = args.expires_at
            if value.endswith("Z"):
                value = value[:-1] + "+00:00"
            deadline = datetime.fromisoformat(value)
            changed = action(args.credential_file, authority=args.authority, issuer=args.issuer,
                             email=args.email, project=args.project, expires_at=deadline,
                             start=args.command.startswith("start-"))
        except (Error, OSError, ValueError, RuntimeError) as error:
            parser.exit(1, f"{label} change rejected ({type(error).__name__}).\n")
        print(f"{label} state changed." if changed else f"{label} state already verified.")
    elif args.command in workbench_commands:
        try:
            changed = set_workbench_member(args.credential_file, authority=args.authority, issuer=args.issuer,
                                           email=args.email, project=args.project, enable=workbench_commands[args.command])
        except (Error, OSError, ValueError, RuntimeError) as error:
            parser.exit(1, f"Workbench member change rejected ({type(error).__name__}).\n")
        print("Workbench member state changed." if changed else "Workbench member state already verified.")
    else:
        with connect(args.credential_file) as db:
            db.execute(
                "UPDATE invited_accounts SET active=false WHERE issuer=%s AND email=lower(%s)",
                (args.issuer, args.email),
            )


if __name__ == "__main__":
    main()
