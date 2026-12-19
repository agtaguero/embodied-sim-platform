"""The restore client must reconnect to the database that passed preflight."""
import os
from pathlib import Path
from stat import S_IMODE
from types import SimpleNamespace

from psycopg import pq
import pytest

from local_platform.migration.postgres_backup import tool_environment


def checked_connection(**changes):
    fields = dict(host="primary.invalid", hostaddr="192.0.2.2", port=5544, dbname="test=fixture",
                  user="recovery", password="fake=special;characters")
    fields.update(changes)
    params = {"service": "rotatable", "servicefile": "/not-used", "sslmode": "verify-full",
              "sslrootcert": "/run/fixture/ca.crt", "host": "other.invalid,primary.invalid",
              "hostaddr": "192.0.2.1,192.0.2.2", "port": "5432,5544", "user": "default"}
    return SimpleNamespace(info=SimpleNamespace(**fields, get_parameters=params.copy))


@pytest.mark.parametrize("unix_socket", [True, False])
def test_service_binds_selected_target_and_discards_ambient_secrets(monkeypatch, unix_socket):
    for name in ("PGHOST", "PGHOSTADDR", "PGDATABASE", "PGPASSWORD", "PGUSER", "PGPORT",
                 "PGSERVICE", "PGSERVICEFILE", "SIM_PLATFORM_WORKER_TOKEN"):
        monkeypatch.setenv(name, "ignored-test-input")
    db = checked_connection(**({"host": "/tmp/isolated-db", "hostaddr": "", "password": ""} if unix_socket else {}))
    with tool_environment(db) as env:
        assert "ignored-test-input" not in env.values() and "PGPASSWORD" not in env
        assert db.info.dbname not in env.values() and "fake=special;characters" not in env.values()
        path = Path(env["PGSERVICEFILE"])
        assert S_IMODE(path.stat().st_mode) == 0o600
        assert S_IMODE(path.parent.stat().st_mode) == 0o700
        header, *entries = path.read_text().splitlines()
        assert header == "[" + env["PGSERVICE"] + "]"
        values = dict(line.split("=", 1) for line in entries)
        assert len(entries) == len(values)
        expected = dict(host=db.info.host, port="5544", dbname=db.info.dbname, user=db.info.user,
                        sslmode="verify-full", sslrootcert="/run/fixture/ca.crt")
        if not unix_socket:
            expected.update(password=db.info.password, hostaddr=db.info.hostaddr)
        assert values == expected
        with monkeypatch.context() as reader:
            for name in list(os.environ):
                if name.startswith("PG"):
                    reader.delenv(name)
            reader.setenv("PGSERVICEFILE", str(path))
            reader.setenv("PGSERVICE", env["PGSERVICE"])
            reader.setenv("PGDATABASE", "different_default")
            # Ask the installed libpq to parse the service, without opening a database connection.
            parsed = {p.keyword: p.val for p in pq.Conninfo.get_defaults()}
            for name, value in expected.items():
                assert parsed[name.encode()] == value.encode()
    assert not path.parent.exists()


@pytest.mark.parametrize("invalid", ["fixture\nhost=other", "fixture\rport=5555", "ends in space "])
def test_rejects_values_that_change_during_service_parsing(invalid):
    with pytest.raises(ValueError, match="represented exactly"):
        with tool_environment(checked_connection(dbname=invalid)):
            pytest.fail("ambiguous service file")


def test_no_credentials_survive_client_failure():
    with pytest.raises(RuntimeError, match="test client"):
        with tool_environment(checked_connection()) as env:
            path = Path(env["PGSERVICEFILE"])
            assert path.is_file()
            raise RuntimeError("test client")
    assert not path.parent.exists()
