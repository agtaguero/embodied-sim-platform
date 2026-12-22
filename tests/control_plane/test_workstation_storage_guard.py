from uuid import uuid4

import pytest
from tests.cluster_execution import test_postgres_tasks as remote_tasks
from tests.control_plane import test_postgres_split as split

api_db = split.api_db
controllers = remote_tasks.controllers
base_rig = remote_tasks.base_rig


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


@pytest.fixture
def pilot_layout():
    from pathlib import Path
    import json

    layout = json.loads((Path(__file__).resolve().parents[2] / "config/kubernetes/workstation-storage.example.json")
                        .read_bytes())
    for volume in layout["volumes"].values():
        volume["uuid"] = str(uuid4())
    return layout


@pytest.mark.parametrize("fault", ["same", "split", "zero", "reversed", "oversize", "heartbeat"])
def test_pilot_refuses_ambiguous_storage_before_opening_postgres(pilot_layout, fault):
    from local_platform.migration.workstation_guard import Guard

    fast, cold = (pilot_layout["volumes"][key] for key in ("fast", "cold"))
    if fault == "same":
        cold["uuid"] = fast["uuid"]
    elif fault == "split":
        pilot_layout["growth"]["postgres"]["volume"] = "cold"
    elif fault == "zero":
        fast["stop"] = 0
    elif fault == "reversed":
        cold["warning"] = "128Gi"
    elif fault == "oversize":
        fast["warning"] = 2**63
    with pytest.raises(ValueError):
        Guard.from_layout(pilot_layout, 3601 if fault == "heartbeat" else 30)


def test_enroll_unused_pilot_then_check_fresh_observation(postgres_credentials, pilot_layout, tmp_path, capsys):
    from hashlib import sha256
    import json
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import connect
    from local_platform.migration import workstation_guard as pilot
    from scripts.dev.check_workstation_disk import report_observation

    credential = postgres_credentials[0]
    config = tmp_path / "volumes.json"
    config.write_bytes(json.dumps(pilot_layout).encode())
    with connect(credential) as db:
        instance, = db.execute("SELECT instance_id FROM domain_authority WHERE singleton").fetchone()
        guard = pilot.Guard.from_layout(pilot_layout, 30)
        args = ["--credential-file", str(credential), "--instance", str(instance), "--heartbeat-seconds", "30",
                "--layout", str(config), sha256(config.read_bytes()).hexdigest()]
        with pytest.raises(ValueError, match="instance"):
            pilot.review(credential, uuid4(), guard, enroll_empty=True)
        assert db.execute("SELECT count(*) FROM workstation_storage_guard").fetchone() == (0,)
        assert pilot.main([*args, "--enroll-empty"]) == 0
        initial = json.loads(capsys.readouterr().out)
        assert initial["inserted"] and not initial["storage_admission_open"] and initial["available_bytes"] is None
        assert not pilot.review(credential, instance, guard, enroll_empty=True)["inserted"]
        with pytest.raises(ValueError, match="different"):
            pilot.review(credential, instance, pilot.Guard.from_layout(pilot_layout, 31), enroll_empty=True)
        sample = {"uuid": str(guard.volume), "available_bytes": guard.stop}
        report_observation(credential, sample)
        with pytest.raises(ValueError, match="active"):
            pilot.review(credential, instance, guard)
        activate(credential, empty=True)
        with pytest.raises(ValueError, match="empty"):
            pilot.review(credential, instance, guard, enroll_empty=True)
        for invalid in [None, {**sample, "uuid": str(uuid4())}, {**sample, "available_bytes": guard.stop - 1}]:
            if invalid is not None:
                report_observation(credential, invalid)
            with pytest.raises(ValueError, match="fresh"):
                pilot.review(credential, instance, guard)
        report_observation(credential, sample)
        assert pilot.main(args) == 0
        opened = json.loads(capsys.readouterr().out)
        assert opened["storage_admission_open"] and opened["below_warning"] and not opened["inserted"]
        assert opened["available_bytes"] == 350 * 2**30
        pilot_layout["volumes"]["fast"]["warning"] = "401Gi"
        with pytest.raises(ValueError, match="different"):
            pilot.review(credential, instance, pilot.Guard.from_layout(pilot_layout, 30))
        db.execute("UPDATE workstation_storage_guard SET observed_at=clock_timestamp()-interval '31 seconds'")
        with pytest.raises(ValueError, match="fresh"):
            pilot.review(credential, instance, guard)
        report_observation(credential, {**sample, "available_bytes": guard.warning})
        assert not pilot.review(credential, instance, guard)["below_warning"]
        db.execute("UPDATE domain_authority SET state='FROZEN' WHERE singleton")
        with pytest.raises(ValueError, match="active"):
            pilot.review(credential, instance, guard)


def test_input_requires_a_heartbeat_from_the_current_database_run(postgres_credentials, api_db, pilot_layout):
    import psycopg
    from local_platform.migration.importer import activate
    from local_platform.migration.workstation_guard import Guard, review
    from local_platform.persistence.postgres import connect

    credential = postgres_credentials[0]
    guard = Guard.from_layout(pilot_layout, 3600)
    with connect(credential) as owner, connect(api_db[0]) as api:
        instance, = owner.execute("SELECT instance_id FROM domain_authority WHERE singleton").fetchone()
        review(credential, instance, guard, enroll_empty=True)
        activate(credential, empty=True)
        report = "SELECT report_workstation_storage(%s,%s)"
        sample = guard.volume, guard.stop
        owner.execute(report, sample)
        # On a freshly started server the previous sample still falls inside the hour-long TTL.
        previous, future = owner.execute(
            "SELECT pg_postmaster_start_time() - interval '1 microsecond', clock_timestamp() + interval '1 minute'"
        ).fetchone()
        for observed in (previous, future):
            owner.execute("UPDATE workstation_storage_guard SET observed_at=%s", (observed,))
            with pytest.raises(ValueError, match="fresh"):
                review(credential, instance, guard)
            with pytest.raises(psycopg.Error) as paused:
                api.execute("SELECT stage_public_input('task:dataset_import','sample')")
            assert paused.value.sqlstate == "P0503"
        assert owner.execute("SELECT count(*) FROM input_reservations").fetchone() == (0,)
        owner.execute(report, sample)
        assert review(credential, instance, guard)["storage_admission_open"]
        ticket = api.execute("SELECT stage_public_input('task:dataset_import','sample')").fetchone()[0]
        api.execute("SELECT release_public_input(%s)", (ticket,))


def test_optional_guard_is_not_enrollment_evidence(postgres_credentials, pilot_layout):
    from local_platform.migration.importer import activate
    from local_platform.persistence.postgres import connect
    from local_platform.migration.workstation_guard import Guard, review

    credential = postgres_credentials[0]
    activate(credential, empty=True)
    with connect(credential) as db:
        instance, enabled = db.execute("SELECT instance_id, storage_admission_open() FROM domain_authority").fetchone()
        assert enabled
    with pytest.raises(ValueError, match="Missing"):
        review(credential, instance, Guard.from_layout(pilot_layout, 30))


@pytest.mark.parametrize("scenario", ["valid", "not-enrolled", "same", "stop", "warn", "changed"])
def test_restore_selects_a_distinct_guard_without_changing_policy(pilot_layout, tmp_path, scenario):
    from hashlib import sha256
    import json
    from unittest.mock import Mock
    from local_platform.migration.workstation_guard import Guard, replacement_for_restore

    db = Mock()
    guard = Guard.from_layout(pilot_layout, 45)
    stored = (guard.volume, guard.stop, guard.warning, guard.heartbeat)
    db.execute.return_value.fetchone.return_value = None if scenario == "not-enrolled" else stored
    target = pilot_layout["volumes"]["fast"]
    if scenario != "same":
        target["uuid"] = str(uuid4())
    if scenario == "stop":
        target["stop"] = guard.stop - 1
    if scenario == "warn":
        target["warning"] = guard.warning + 1
    layout = tmp_path / "volumes.json"
    raw = json.dumps(pilot_layout).encode()
    digest = sha256(raw).hexdigest()
    layout.write_bytes(raw + (b" " if scenario == "changed" else b""))
    args = (db, str(guard.volume), layout, digest)
    if scenario == "valid":
        assert replacement_for_restore(*args) == {
            "previous_uuid": str(guard.volume), "expected_uuid": target["uuid"], "layout_sha256": digest,
        }
    else:
        with pytest.raises(ValueError):
            replacement_for_restore(*args)


@pytest.mark.parametrize("replace_volume", [False, True], ids=["same", "replacement"])
def test_joint_restore_requires_a_new_storage_observation(
    postgres_credentials, empty_postgres_target, pilot_layout, tmp_path, monkeypatch, capsys, replace_volume
):
    import psycopg
    from local_platform.migration.importer import activate
    from local_platform.migration.postgres_backup import backup, restore, resume
    from local_platform.migration.reverse import freeze_target
    from local_platform.migration.workstation_guard import Guard, review
    from local_platform.persistence.freeze import claim_application_root
    from local_platform.persistence.postgres import connect

    credential, _ = postgres_credentials
    files, vault, target = [tmp_path / name for name in ("files", "vault", "recovered")]
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.delenv("SIM_PLATFORM_CLUSTER_CONFIG", raising=False)
    monkeypatch.delenv("SIM_PLATFORM_EXECUTION_BACKEND", raising=False)
    guard = Guard.from_layout(pilot_layout, 3600)
    observation = "SELECT observed_uuid,available_bytes,observed_at FROM workstation_storage_guard"
    with connect(credential) as source:
        instance, = source.execute("SELECT instance_id FROM domain_authority").fetchone()
        review(credential, instance, guard, enroll_empty=True)
        activate(credential, empty=True)
        claim_application_root(files).close()
        source.execute("SELECT report_workstation_storage(%s,%s)", (guard.volume, guard.warning))
        assert review(credential, instance, guard)["storage_admission_open"]
        frozen = source.execute(observation).fetchone()
        freeze_target(credential, files)
        digest = backup(credential, files, vault)["sha256"]
    restore(empty_postgres_target, vault, target, recovery_sha256=digest)
    with connect(empty_postgres_target) as db:
        # The frozen copy must still match the exact backup, even when its heartbeat has not expired.
        assert db.execute(observation).fetchone() == frozen
        if replace_volume:
            from hashlib import sha256
            import json
            from local_platform.migration.__main__ import main

            layout = tmp_path / "replacement.json"
            frozen_uuid = str(guard.volume)
            pilot_layout["volumes"]["fast"]["uuid"] = str(uuid4())
            destination = Guard.from_layout(pilot_layout, guard.heartbeat)

            raw = json.dumps(pilot_layout).encode()
            layout.write_bytes(raw)
            options = (frozen_uuid, str(layout), sha256(raw).hexdigest())
            with pytest.raises(ValueError, match="frozen volume"):
                resume(empty_postgres_target, vault, target, recovery_sha256=digest,
                       replace_storage_volume=(str(uuid4()), *options[1:]))
            assert db.execute(observation).fetchone() == frozen
            assert db.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)
            assert db.execute("SELECT expected_uuid FROM workstation_storage_guard").fetchone() == (guard.volume,)
            capsys.readouterr()
            main(["resume-postgres", "--credential-file", str(empty_postgres_target), "--vault", str(vault),
                  "--current-files", str(target), "--recovery-sha256", digest, "--replace-storage-volume", *options])
            receipt = json.loads(capsys.readouterr().out)
            assert receipt["state"] == "ACTIVE" and receipt["recovery_sha256"] == digest
            assert receipt["storage_replacement"] == {
                "previous_uuid": frozen_uuid, "expected_uuid": str(destination.volume), "layout_sha256": options[2],
            }
            foreign = guard.volume
            guard = destination
        else:
            foreign = uuid4()
            result = resume(empty_postgres_target, vault, target, recovery_sha256=digest)
            assert "storage_replacement" not in result
        assert db.execute(observation).fetchone() == (None, None, None)
        stage = "SELECT stage_public_input('task:dataset_import','restored')"
        for sample in (None, (foreign, guard.warning), (guard.volume, guard.stop - 1)):
            if sample:
                db.execute("SELECT report_workstation_storage(%s,%s)", sample)
            with pytest.raises(ValueError, match="fresh"):
                review(empty_postgres_target, instance, guard)
            with pytest.raises(psycopg.Error) as paused:
                db.execute(stage)
            assert paused.value.sqlstate == "P0503"
        db.execute("SELECT report_workstation_storage(%s,%s)", (guard.volume, guard.stop))
        with pytest.raises(RuntimeError, match="frozen recovery point"):
            resume(empty_postgres_target, vault, target, recovery_sha256=digest)
        assert review(empty_postgres_target, instance, guard)["storage_admission_open"]
        ticket, = db.execute(stage).fetchone()
        db.execute("SELECT release_public_input(%s)", (ticket,))
    with connect(credential) as source:
        assert source.execute(observation).fetchone() == frozen
        assert source.execute("SELECT state FROM domain_authority").fetchone() == ("FROZEN",)


def test_empty_authority_with_prior_task_is_not_an_unused_pilot(postgres_credentials, controllers, pilot_layout):
    from local_platform.persistence.postgres import connect
    from local_platform.migration.workstation_guard import Guard, review

    assert remote_tasks.create(controllers[0], "prior-task").status_code == 202
    credential = postgres_credentials[0]
    with connect(credential) as db:
        instance, = db.execute("SELECT instance_id FROM domain_authority WHERE singleton").fetchone()
        with pytest.raises(RuntimeError, match="unbound business database"):
            review(credential, instance, Guard.from_layout(pilot_layout, 30), enroll_empty=True)
        assert db.execute("SELECT count(*) FROM workstation_storage_guard").fetchone() == (0,)


def test_changed_layout_never_opens_an_enrollment_connection(pilot_layout, tmp_path, monkeypatch):
    import json
    from local_platform.migration import workstation_guard as pilot

    monkeypatch.setattr(pilot, "connect", lambda *_: pytest.fail("opened a database"))
    config = tmp_path / "volumes.json"
    config.write_text(json.dumps(pilot_layout))
    with pytest.raises(SystemExit) as exc:
        pilot.main(["--instance", str(uuid4()), "--layout", str(config), "0" * 64,
                    "--credential-file", str(tmp_path / "unused"), "--heartbeat-seconds", "60", "--enroll-empty"])
    assert exc.value.code == 2
