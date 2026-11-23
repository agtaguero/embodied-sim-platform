"""Exercise the deployment login roles against a migrated disposable database."""

from contextlib import closing
import secrets

import pytest


def test_controller_role_can_reconcile_but_cannot_migrate(postgres_credentials, tmp_path):
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from psycopg.errors import InsufficientPrivilege
    from local_platform.migration.importer import activate
    from local_platform.persistence.access import grant_controller_role
    from local_platform.persistence.controller_lease import ControllerLease
    from local_platform.persistence.postgres import connect, require_schema

    credential = postgres_credentials[0]
    activate(credential, empty=True)
    name = "controller_" + secrets.token_hex(12)
    role = sql.Identifier(name)
    with closing(connect(credential)) as owner:
        owner.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
        try:
            grant_controller_role(credential, name)
            login = tmp_path / "controller-connection"
            with login.open("x") as output:
                login.chmod(0o600)
                # The local fixture authenticates its Unix-socket user with peer.
                output.write(make_conninfo(credential.read_text().strip(), options="-c role=" + name))
            with closing(ControllerLease(login)) as election, closing(connect(login)) as worker:
                require_schema(worker)
                assert worker.execute("SELECT current_user").fetchone() == (name,)
                term = election.campaign()
                assert term and election.renew()
                term.bind(worker)
                with worker.transaction():
                    worker.execute("INSERT INTO cluster_observations(namespace,inventory) VALUES ('test','{}')")
                for forbidden in (
                    "ALTER TABLE tasks ADD COLUMN unauthorized integer",
                    "UPDATE domain_authority SET state='FROZEN'",
                    "DELETE FROM schema_migrations",
                    "DELETE FROM controller_leases",
                    "DELETE FROM capture_token_key",
                ):
                    with pytest.raises(InsufficientPrivilege):
                        worker.execute(forbidden)
        finally:
            owner.execute(sql.SQL("DROP OWNED BY {}").format(role))
            owner.execute(sql.SQL("DROP ROLE {}").format(role))
