"""Real PostgreSQL tests create and remove only their own isolated database."""

from pathlib import Path
import os
import secrets
import uuid

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """Mark direct and transitive database consumers before pytest applies -m."""
    for item in items:
        if {"postgres_credentials", "empty_postgres_target"}.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.postgres)


@pytest.fixture
def postgres_credentials(tmp_path, monkeypatch):
    admin_file = os.environ.get("SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE")
    if not admin_file:
        pytest.skip("A private PostgreSQL test cluster was not configured")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from local_platform.persistence.postgres import migrate

    admin_dsn = Path(admin_file).read_text().strip()
    database = "sim_test_" + uuid.uuid4().hex
    credential = tmp_path / "test-db-credential"
    worker = tmp_path / "test-worker-credential"
    for path, data in (
        (credential, make_conninfo(admin_dsn, dbname=database).encode()),
        (worker, secrets.token_bytes(32)),
    ):
        with path.open("xb") as stream:
            path.chmod(0o600)
            stream.write(data)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            migrate(credential)
            monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(credential))
            monkeypatch.setenv("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE", str(worker))
            yield credential, worker
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))


@pytest.fixture
def empty_postgres_target(tmp_path):
    """Second database for an actual pg_restore, intentionally without a schema installation."""
    admin_file = os.environ.get("SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE")
    if not admin_file:
        pytest.skip("A private PostgreSQL test cluster was not configured")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    admin_dsn = Path(admin_file).read_text().strip()
    database = "sim_restore_" + uuid.uuid4().hex
    path = tmp_path / "restore-credential"
    with path.open("xb") as stream:
        path.chmod(0o600)
        stream.write(make_conninfo(admin_dsn, dbname=database).encode())
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            yield path
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))


@pytest.fixture
def active_invitation(empty_postgres_target):
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import migrate

    credential = empty_postgres_target
    migrate(credential, scope="identity")
    activate(credential, empty=True, scope="identity")
    return credential
