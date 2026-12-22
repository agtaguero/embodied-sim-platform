"""Recover only into a fresh database or an exact frozen retry, without touching a real store."""
from contextlib import closing, nullcontext
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.migration import postgres_backup as backup
from local_platform.migration.snapshot import encoded, write_document


@pytest.mark.parametrize("operation", [backup.backup, backup.restore])
@pytest.mark.parametrize("alias", ["linked-parent", "parent-traversal"])
def test_joint_recovery_rejects_a_destination_inside_the_input_before_any_io(tmp_path, monkeypatch, operation, alias):
    root = tmp_path / "input"
    (root / "runs").mkdir(parents=True)
    other = tmp_path / "other"
    if alias == "linked-parent":
        other.symlink_to(root / "runs", target_is_directory=True)
        destination = other / "output"
    else:
        other.mkdir()
        destination = other / ".." / root.name / "output"

    def unexpected(*args, **kwargs):
        pytest.fail("An invalid destination reached recovery, staging or the database")

    for name in ("read_recovery", "TemporaryDirectory", "connect"):
        monkeypatch.setattr(backup, name, unexpected)
    with pytest.raises(ValueError, match="destination|separate"):
        operation(None, root, destination)
    assert list(root.iterdir()) == [root / "runs"] and not destination.exists()


@pytest.mark.parametrize("operation", ["restore-postgres", "resume-postgres"])
@pytest.mark.parametrize("wrong", ["other-point", "blank"])
def test_recovery_command_rejects_an_unselected_valid_vault_before_io(tmp_path, monkeypatch, operation, wrong):
    from local_platform.migration.__main__ import main

    vault = tmp_path / "vault"
    vault.mkdir()
    files = tmp_path / "files"
    endpoint = "--destination"
    if operation == "resume-postgres":
        endpoint = "--current-files"
        files.mkdir()
    report = {"schema": "sim-platform-pg-backup.v2", "instance_id": str(uuid4()),
              "source_id": None, "snapshot_sha256": None, "files": [], "object_revisions": [],
              "tables": {}, "sequences": {}, "database": {"bytes": 10, "sha256": "a" * 64}}
    selected = sha256(encoded(report)).hexdigest()
    report["database"]["sha256"] = "b" * 64
    other = sha256(encoded(report)).hexdigest()
    write_document(vault / "recovery.json", {**report, "sha256": other})
    assert backup.read_recovery(vault) == (report, other)

    def unexpected(*args, **kwargs):
        pytest.fail("Unselected vault reached the file lock, staging, objects or database")

    for name in ("legacy_ownership", "TemporaryDirectory", "connect", "verify_versions"):
        monkeypatch.setattr(backup, name, unexpected)
    with pytest.raises(ValueError, match="selected recovery point"):
        main([operation, "--vault", str(vault), endpoint, str(files), "--credential-file", "unused",
              "--recovery-sha256", selected if wrong == "other-point" else ""])
    if operation == "restore-postgres":
        assert not files.exists()
    else:
        assert not list(files.iterdir())


def test_replacing_a_restored_disk_needs_an_independent_recovery_pin(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unpinned replacement reached recovery")

    monkeypatch.setattr(backup, "read_recovery", unexpected)
    replacement = (str(uuid4()), str(tmp_path / "replacement.json"), "a" * 64)
    with pytest.raises(ValueError, match="recovery digest"):
        backup.resume(None, tmp_path, tmp_path, replace_storage_volume=replacement)


def test_empty_check_excludes_only_system_prefixes():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE pg_namespace (oid INTEGER, nspname TEXT);
            CREATE TABLE pg_class (relnamespace INTEGER, relkind TEXT);
            INSERT INTO pg_namespace VALUES (1,'pg_catalog'), (2,'pg_toast'), (3,'information_schema');
            INSERT INTO pg_class VALUES (1,'r'), (2,'r'), (3,'v');
        """)
        backup.require_empty_target(db)
        db.execute("INSERT INTO pg_namespace VALUES (4,'pgdata')")
        for kind in ("r", "p", "v", "m", "S", "f"):
            db.execute("INSERT INTO pg_class VALUES (4,?)", (kind,))
            with pytest.raises(RuntimeError, match="empty target"):
                backup.require_empty_target(db)
            db.execute("DELETE FROM pg_class WHERE relnamespace=4")


def test_pgdata_is_a_user_schema_in_postgres(empty_postgres_target):
    with backup.connect(empty_postgres_target) as db:
        backup.require_empty_target(db)
        db.execute("CREATE SCHEMA pgdata")
        db.execute("CREATE TABLE pgdata.keep_this(value text)")
        with pytest.raises(RuntimeError, match="empty target"):
            backup.require_empty_target(db)


@pytest.mark.parametrize("case", [
    "fresh", "retry", "damaged", "missing", "bad-client", "occupied", "active", "wrong-instance",
    "target-filled", "target-changed", "object-failure", "file-failure", "restore-failure",
    "dump-replaced", "dump-overwritten", "same-length-corruption", "no-scratch", "concurrent-directory", "lost-upload",
])
def test_restore_preflight_and_publication(tmp_path, monkeypatch, case):
    events = []
    vault = tmp_path / "recovery"
    vault.mkdir()
    dump = vault / "control.dump"
    payload = b"test-only-backup"
    dump.write_bytes(payload + (b"changed" if case == "damaged" else b""))
    report = {
        "schema": "sim-platform-pg-backup.v2", "instance_id": str(uuid4()),
        "source_id": None, "snapshot_sha256": None,
        "database": {"bytes": len(payload), "sha256": sha256(payload).hexdigest()},
        "files": [], "object_revisions": [], "tables": {}, "sequences": {},
    }
    if case == "lost-upload":
        report["tables"]["sim_resources.resource_file_checks"] = {"rows": 1}
    write_document(vault / "recovery.json", {**report, "sha256": sha256(encoded(report)).hexdigest()})
    if case == "same-length-corruption":
        dump.write_bytes(b"!" * len(payload))
    if case == "no-scratch":
        monkeypatch.setattr(backup, "TemporaryFile", Mock(side_effect=OSError("storage full")))
    destination = tmp_path / "restored"
    retry = case in {"retry", "active", "wrong-instance", "target-changed"}
    db = Mock()

    def execute(query):
        if "to_regclass" in query:
            value = ("sim_platform.domain_authority" if retry else None,)
        elif "pg_class" in query:
            events.append("empty-check")
            value = (1,) if case == "occupied" or (case == "target-filled" and "lock" in events) else None
        elif "pg_advisory_lock" in query:
            events.append("lock")
            value = None
        elif query.startswith("SELECT state,"):
            active = case == "active" or (case == "target-changed" and "lock" in events)
            value = ("ACTIVE" if active else "FROZEN",
                     "different" if case == "wrong-instance" else report["instance_id"], None, None)
        elif "FROM sim_resources.versions" in query:
            return [("checked", encoded({"data": {"files": [{"sha256": "c" * 64, "size_bytes": 2}]}}))]
        else:
            assert query.startswith("SET TRANSACTION")
            value = None
        return Mock(fetchone=lambda: value)

    db.execute.side_effect = execute
    db.transaction.return_value = nullcontext()
    monkeypatch.setattr(backup, "connect", lambda *_: nullcontext(db))
    monkeypatch.setattr(backup, "require_schema", lambda *_: events.append("schema"))
    monkeypatch.setattr(backup, "table_evidence", lambda *_: events.append("tables") or report["tables"])
    monkeypatch.setattr(backup, "sequence_evidence", lambda *_: events.append("sequences") or {})
    monkeypatch.setattr(backup, "frozen_revisions", lambda *_: events.append("catalogue") or [])
    monkeypatch.setattr(backup, "tool_environment", lambda *_: nullcontext({"PGSERVICE": "test"}))
    monkeypatch.setenv("PG_BINDIR", str(tmp_path / "clients"))
    monkeypatch.setenv("PGPASSWORD", "fixture-only")

    def verify(*args):
        events.append("objects")
        if case == "object-failure":
            raise ValueError("objects")

    def hydrate(*args):
        events.append("files")
        if case == "concurrent-directory":
            destination.mkdir()
        if case == "file-failure":
            raise ValueError("files")
        if case == "dump-replaced":
            other = tmp_path / "other.dump"
            other.write_bytes(b"x" * len(payload))
            other.replace(dump)
        if case == "dump-overwritten":
            dump.write_bytes(b"y" * len(payload))

    inputs = []
    real_run = subprocess.run

    def run(argv, *, check, env, **kwargs):
        assert check and Path(argv[0]) == tmp_path / "clients" / "pg_restore"
        assert str(dump) not in argv and not retry
        archive = kwargs["stdin"]
        assert not inputs or inputs[0] is archive
        inputs.append(archive)
        if case in {"dump-replaced", "dump-overwritten"}:
            # Exercise an actual child reading fd 0. It leaves the stream at EOF.
            import sys
            echoed = real_run([sys.executable, "-IBS", "-c", "import sys; print(sys.stdin.buffer.read().hex())"],
                              stdin=archive, check=True, capture_output=True).stdout
            assert bytes.fromhex(echoed.decode()) == payload
        else:
            assert archive.read() == payload
        if "--list" in argv:
            events.append("list")
            assert argv[1:] == ["--list"] and kwargs["stdout"] == subprocess.DEVNULL
            assert not any(k.startswith("PG") for k in env)
            if case == "missing":
                raise FileNotFoundError("pg_restore")
            if case == "bad-client":
                raise subprocess.CalledProcessError(1, argv)
        else:
            events.append("restore")
            assert "--single-transaction" in argv and "--exit-on-error" in argv
            assert env["PGSERVICE"] == "test"
            if case == "restore-failure":
                raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(backup, "verify_versions", verify)
    monkeypatch.setattr(backup, "hydrate", hydrate)
    monkeypatch.setattr(backup.subprocess, "run", run)
    if case == "concurrent-directory":
        with pytest.raises(FileExistsError):
            backup.restore("isolated", vault, destination)
        assert destination.is_dir() and not list(destination.iterdir())
    elif case == "lost-upload":
        with pytest.raises(ValueError, match="resources/blobs"):
            backup.restore("isolated", vault, destination)
        assert "restore" in events and not destination.exists()
    elif case in {"fresh", "retry", "dump-replaced", "dump-overwritten"}:
        pin = sha256(encoded(report)).hexdigest()
        assert backup.restore("isolated", vault, destination, recovery_sha256=pin)["state"] == "FROZEN"
        assert (destination / "database-authority.json").is_file()
        assert events.count("objects") == events.count("files") == events.count("tables") == 1
        assert events.index("files") < events.index("lock") < events.index("catalogue")
        if retry:
            assert {"list", "restore"}.isdisjoint(events)
        else:
            assert events[:7] == ["empty-check", "list", "objects", "files", "lock", "empty-check", "restore"]
    else:
        errors = {
            "same-length-corruption": ValueError, "no-scratch": OSError,
            "damaged": ValueError, "bad-client": subprocess.CalledProcessError, "missing": FileNotFoundError,
            "object-failure": ValueError, "file-failure": ValueError, "restore-failure": subprocess.CalledProcessError,
        }
        with pytest.raises(errors.get(case, RuntimeError)):
            backup.restore("isolated", vault, destination)
        assert not destination.exists()
        if case in {"same-length-corruption", "no-scratch"}:
            assert not inputs and events == ["empty-check"]
        if case in {"damaged", "occupied", "active", "wrong-instance", "missing", "bad-client"}:
            assert {"objects", "files", "lock"}.isdisjoint(events)
        if case == "target-filled":
            assert events.count("empty-check") == 2 and events.index("lock") < len(events) - 1
        if case == "target-changed":
            assert "lock" in events
        if case == "object-failure":
            assert "files" not in events
        assert ("restore" in events) == (case == "restore-failure")
    assert all(stream.closed for stream in inputs)
    assert not list(tmp_path.glob(".pg-restore-*"))
