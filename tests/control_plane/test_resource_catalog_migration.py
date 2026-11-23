"""Import an offline catalogue into a populated authority and cold-read its fixed object version."""

from contextlib import closing
from hashlib import sha256
import shutil
import sqlite3
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from local_platform.resources.models import ResourceContent
from local_platform.resources.service import ResourceService
from tests.control_plane import test_postgres_artifacts as artifacts
from tests.resources.test_resource_files import XML, asset

base_rig = artifacts.base_rig
controllers = artifacts.controllers
objects = artifacts.objects


@pytest.fixture
def importer(postgres_credentials, tmp_path, objects):
    from local_platform.migration.resource_catalog import grant_catalog_importer
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

    owner = postgres_credentials[0]
    path = tmp_path / "importer-dsn"
    role = "catalog_test_" + uuid4().hex
    with connect(owner) as admin:
        admin.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            grant_catalog_importer(owner, role)
            path.write_text(make_conninfo(owner.read_text().strip(), options="-c role=" + role))
            path.chmod(0o600)
            with (
                connect(path) as schema,
                closing(
                    PostgresAttemptStore(tmp_path / "importer", database=PostgresAttemptDatabase(path, None))
                ) as ledger,
            ):
                assert schema.execute(
                    "SELECT has_table_privilege(current_user,'sim_resources.versions','DELETE'),"
                    "has_table_privilege(current_user,'sim_platform.tasks','INSERT')"
                ).fetchone() == (False, False)
                yield schema, ArtifactStore(ledger, objects[1])
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_copy_preserves_ids_bindings_retries_and_aborts_conflicting_rows(
    tmp_path, monkeypatch, postgres_credentials, controllers, objects, importer
):
    from local_platform.migration.resource_catalog import import_catalog

    authority = postgres_credentials[0]
    activate(authority, empty=True)
    monkeypatch.delenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", raising=False)
    source = tmp_path / "legacy"
    with closing(ResourceService(source)) as service:
        original = service.create(ResourceContent.model_validate(asset()))
        copied = service.copy(original["resource_id"], "Derived scene asset")
    root = source / "resources"
    checksum = sha256(XML).hexdigest()
    (root / "blobs").mkdir()
    (root / "blobs" / checksum).write_bytes(XML)
    db_hash = sha256((root / "resources.sqlite3").read_bytes()).hexdigest()
    reader, store = importer
    cache = tmp_path / "destination"
    with connect(authority) as schema:
        examined = import_catalog(root, db_hash, reader, None, cache, inspect_only=True)
        assert examined["files"] == 1 and examined["records"]["resource_references"] == 1
        with pytest.raises(ValueError, match="recovery point"):
            import_catalog(root, "0" * 64, reader, store, cache)
        schema.execute(
            "INSERT INTO sim_resources.resources(id,kind,next_revision) VALUES(%s,%s,%s)",
            (copied["resource_id"], "asset", 99),
        )
        with pytest.raises(ValueError, match="identity differs"):
            import_catalog(root, db_hash, reader, store, cache)
        assert schema.execute("SELECT id FROM sim_resources.resources").fetchall() == [(copied["resource_id"],)]
        assert not schema.execute("SELECT 1 FROM domain_artifact_paths").fetchall()
        schema.execute("UPDATE sim_resources.resources SET next_revision=2 WHERE id=%s", (copied["resource_id"],))
        live = tmp_path / "serving" / "resources.sqlite3"
        live.parent.mkdir()
        shutil.copyfile(root / "resources.sqlite3", live)
        with closing(sqlite3.connect(live)) as busy:
            busy.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                import_catalog(root, db_hash, reader, store, cache, live_database=live)
            busy.execute("UPDATE resources SET next_revision=next_revision+1 WHERE id=?", (original["resource_id"],))
            busy.commit()
            with pytest.raises(ValueError, match="Live resource rows changed"):
                import_catalog(root, db_hash, reader, store, cache, live_database=live)
            assert not schema.execute("SELECT 1 FROM domain_artifact_paths").fetchall()
            busy.execute("UPDATE resources SET next_revision=next_revision-1 WHERE id=?", (original["resource_id"],))
            busy.commit()
        with schema.transaction():
            schema.execute("SELECT pg_advisory_xact_lock(hashtextextended('resources',943))")
            with pytest.raises(RuntimeError, match="destination resource writer"):
                import_catalog(root, db_hash, reader, store, cache, live_database=live)
        first = import_catalog(root, db_hash, reader, store, cache, live_database=live)
        second = import_catalog(root, db_hash, reader, store, cache)
        assert first["tables"]["resources"] == {"inserted": 1, "unchanged": 1}
        assert second["tables"]["versions"] == {"inserted": 0, "unchanged": 2}
        assert first["bindings"] == second["bindings"]
        assert schema.execute("SELECT source_id,target_id,path FROM sim_resources.resource_references").fetchone() == (
            copied["version_id"],
            original["version_id"],
            "derived_from",
        )
        assert schema.execute("SELECT count(*) FROM artifact_revisions").fetchone()[0] == 1
    replica = DomainFiles(ArtifactStore(controllers[1].store, objects[1]), tmp_path / "fresh")
    path = replica.root / "resources" / "blobs" / checksum
    assert not path.exists()
    assert replica.hydrate(path) == [path] and path.read_bytes() == XML
    assert sha256((root / "resources.sqlite3").read_bytes()).hexdigest() == db_hash
