"""Database privileges and administrator-issued project memberships."""

from contextlib import closing

from psycopg import sql
from psycopg.errors import UniqueViolation

from local_platform.persistence.postgres import connect, require_schema


def grant_gateway(credential, role):
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db)
        for privilege in (
            "USAGE ON SCHEMA sim_platform",
            "EXECUTE ON FUNCTION resolve_workbench_invite(text,text,text)",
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
        db.execute("DELETE FROM invited_project_members WHERE account_id=%s", (account,))
        for project in sorted(set(projects)):
            db.execute("INSERT INTO invited_project_members VALUES(%s,%s)", (account, project))
        return account


def main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant")
    grant.add_argument("role")
    members = commands.add_parser("invite")
    members.add_argument("--issuer", required=True)
    members.add_argument("--email", required=True)
    members.add_argument("--project", action="append", required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--issuer", required=True)
    revoke.add_argument("--email", required=True)
    args = parser.parse_args()
    if args.command == "grant":
        grant_gateway(args.credential_file, args.role)
    elif args.command == "invite":
        invite(args.credential_file, args.issuer, args.email, args.project)
    else:
        with connect(args.credential_file) as db:
            db.execute(
                "UPDATE invited_accounts SET active=false WHERE issuer=%s AND email=lower(%s)",
                (args.issuer, args.email),
            )


if __name__ == "__main__":
    main()
