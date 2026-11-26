"""Database privileges and administrator-issued project memberships."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from psycopg import Error, sql
from psycopg.errors import UniqueViolation

from local_platform.persistence.postgres import connect, require_schema


def grant_gateway(credential, role):
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db)
        for privilege in (
            "USAGE ON SCHEMA sim_platform",
            "EXECUTE ON FUNCTION resolve_workbench_invite(text,text,text)",
            "EXECUTE ON FUNCTION resolve_workbench_access(text,text,text)",
            "INSERT(subject_sha256,account_id,project_id,method,operation,status) ON workbench_access_events",
            "USAGE ON SEQUENCE workbench_access_events_id_seq",
            "SELECT(singleton,state),UPDATE(singleton) ON domain_authority",
        ):
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))


def invite(credential, issuer, email, projects):
    with connect(credential) as db, db.transaction():
        require_schema(db)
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
        require_schema(db)
        target = db.execute("SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE").fetchone()
        if target != (str(authority), "ACTIVE"):
            raise ValueError("Expected the selected active invitation directory")
        try:
            row = db.execute(
                """INSERT INTO invited_accounts(issuer,email,subject) VALUES(%s,lower(%s),%s)
                   ON CONFLICT(issuer,email) DO NOTHING RETURNING id""", (issuer, email, subject)
            ).fetchone()
        except UniqueViolation:
            raise ValueError("Subject already has an active invitation") from None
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
    """Change one previously verified binding and its audit together. Return whether it changed."""
    if expires_at.utcoffset() is None:
        raise ValueError("The trial deadline requires an explicit timezone")
    operation = "trial-read-only-start" if start else "trial-read-only-end"
    with connect(credential) as db, db.transaction():
        require_schema(db)
        active = db.execute(
            "SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE"
        ).fetchone()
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
            """SELECT project_id,access_mode,trial_expires_at FROM invited_project_members
                WHERE account_id=%s FOR UPDATE""",
            (account,),
        ).fetchall()
        if len(links) != 1 or links[0][0] != project or links[0][1] not in {"session_only", "trial_read_only"}:
            raise ValueError("Expected a restricted binding to exactly the selected project")
        _, mode, current_deadline = links[0]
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
            if not db.execute("SELECT %s > clock_timestamp()", (expires_at,)).fetchone()[0]:
                raise ValueError("The trial deadline has passed")
            if mode == "trial_read_only" and current_deadline == expires_at and operation in known:
                return False
            if mode != "session_only" or operation in known:
                raise ValueError("End the current trial and use a new deadline")
        elif mode == "session_only" and operation in known:
            return False
        elif mode != "trial_read_only" or current_deadline != expires_at:
            raise ValueError("The deadline does not identify the current trial")
        db.execute(
            """UPDATE invited_project_members SET access_mode=%s,trial_expires_at=%s
                WHERE account_id=%s AND project_id=%s""",
            ("trial_read_only" if start else "session_only", expires_at if start else None, account, project),
        )
        db.execute(
            """INSERT INTO workbench_access_events
                (subject_sha256,account_id,project_id,method,operation,status,trial_expires_at)
                VALUES(%s,%s,%s,'ADMIN',%s,%s,%s)""",
            (subject_hash, account, project, operation, 201 if start else 200, expires_at),
        )
        return True


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant")
    grant.add_argument("role")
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
    for command in ("start-read-only-trial", "end-read-only-trial"):
        trial = commands.add_parser(command)
        trial.add_argument("--authority", required=True)
        trial.add_argument("--issuer", required=True)
        trial.add_argument("--email", required=True)
        trial.add_argument("--project", required=True)
        trial.add_argument("--expires-at", required=True, help="Match the trial deadline with an ISO 8601 timezone")
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--issuer", required=True)
    revoke.add_argument("--email", required=True)
    args = parser.parse_args()
    if args.command == "grant":
        grant_gateway(args.credential_file, args.role)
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
    elif args.command in {"start-read-only-trial", "end-read-only-trial"}:
        try:
            value = args.expires_at
            if value.endswith("Z"):
                value = value[:-1] + "+00:00"
            deadline = datetime.fromisoformat(value)
            changed = set_read_only_trial(args.credential_file, authority=args.authority, issuer=args.issuer,
                                          email=args.email, project=args.project, expires_at=deadline,
                                          start=args.command == "start-read-only-trial")
        except (Error, OSError, ValueError, RuntimeError) as error:
            parser.exit(1, f"Read-only trial change rejected ({type(error).__name__}).\n")
        print("Read-only trial state changed." if changed else "Read-only trial state already verified.")
    else:
        with connect(args.credential_file) as db:
            db.execute(
                "UPDATE invited_accounts SET active=false WHERE issuer=%s AND email=lower(%s)",
                (args.issuer, args.email),
            )


if __name__ == "__main__":
    main()
