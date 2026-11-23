from uuid import uuid4

import pytest
from tests.control_plane import test_postgres_split as split

api_db = split.api_db


def test_monitor_only_attests_its_mount_and_freeze_stops_heartbeats(postgres_credentials, api_db):
    import psycopg
    from psycopg import sql
    from local_platform.migration.importer import activate
    from local_platform.persistence.access import grant_storage_monitor
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    activate(credential, empty=True)
    role = "test_disk_" + uuid4().hex
    volume = uuid4()
    with connect(credential) as owner, connect(api_db[0]) as api:
        owner.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            grant_storage_monitor(credential, role)
            owner.execute(
                "INSERT INTO workstation_storage_guard(expected_uuid,stop_bytes,warn_bytes,heartbeat_seconds) VALUES(%s,100,200,30)",
                (volume,),
            )
            with pytest.raises(psycopg.Error) as paused:
                api.execute("SELECT stage_public_input('task:dataset_import','sample')")
            assert paused.value.sqlstate == "P0503"
            assert owner.execute("SELECT count(*) FROM input_reservations").fetchone() == (0,)
            assert not api.execute("SELECT storage_admission_open()").fetchone()[0]
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                api.execute("SELECT report_workstation_storage(%s,300)", (volume,))
            with connect(credential) as monitor:
                monitor.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    monitor.execute("UPDATE workstation_storage_guard SET stop_bytes=1")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    monitor.execute("SELECT * FROM tasks")
                monitor.execute("SELECT report_workstation_storage(%s,200)", (volume,))
                assert api.execute("SELECT storage_admission_open()").fetchone()[0]
                ticket = api.execute("SELECT stage_public_input('task:dataset_import','sample')").fetchone()[0]
                api.execute("SELECT release_public_input(%s)", (ticket,))
                owner.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
                before = owner.execute("SELECT observed_at,available_bytes FROM workstation_storage_guard").fetchone()
                monitor.execute("SELECT report_workstation_storage(NULL,NULL)")
                assert (
                    owner.execute("SELECT observed_at,available_bytes FROM workstation_storage_guard").fetchone()
                    == before
                )
        finally:
            owner.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
