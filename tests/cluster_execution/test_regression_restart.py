"""No credentials, services or installed S3 client are needed to check probe boundaries."""

from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from scripts.dev import regression_restart as restart


@pytest.fixture
def record():
    return restart._record("a" * 32, 1000, ["first", "second"])


def test_seed_creates_one_private_receipt_for_the_database_and_both_writes(tmp_path):
    run = "a" * 32
    commands, writes = [], []

    def sql(statement):
        commands.append(statement)
        return "12345" if statement.startswith("SELECT") else ""

    def put(**request):
        writes.append(request)
        return {"VersionId": str(len(writes))}

    digest = restart.seed(tmp_path, SimpleNamespace(put_object=put), sql, run)
    receipt = restart._load(tmp_path / restart.PROBE, digest)
    assert run in commands[0] and receipt["postgres_start_us"] == 12345
    assert receipt["run"] == run and receipt["key"] == f"probe/{run}/object"
    assert len(writes) == 2 and writes[0]["Body"] != writes[1]["Body"]
    for request, saved in zip(writes, receipt["objects"], strict=True):
        assert (request["Key"], request["Bucket"]) == (receipt["key"], receipt["bucket"])
        assert sha256(request["Body"]).hexdigest() == saved["sha256"]


def test_probe_binds_the_original_restart_and_version_order(tmp_path, record):
    path = tmp_path / restart.PROBE
    raw = restart.encode(record)
    path.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    assert restart._load(path, digest) == record
    other = dict(record, key="other")
    path.write_bytes(restart.encode(other))
    with pytest.raises(ValueError, match="digest"):
        restart._load(path, digest)
    with pytest.raises(ValueError, match="content"):
        restart._load(path, sha256(path.read_bytes()).hexdigest())
    assert restart._database([(1729, record["run"], 1000)], record, False)["postgres_marker"] == 1729
    assert restart._database([(1729, record["run"], 1100)], record, True)["postgres_start_us"] == 1100
    for invalid in ([], [(1729, "other", 1100)], [(1729, record["run"], 1000)], [(1729, record["run"], 999)],
                    [(1729, record["run"], 1100)] * 2):
        with pytest.raises(ValueError, match="marker"):
            restart._database(invalid, record, True)


@pytest.mark.parametrize("versions", [["null", "v2"], ["same", "same"], ["v1"]])
def test_both_immutable_versions_are_required(versions):
    with pytest.raises(ValueError):
        restart._record("a" * 32, 1000, versions)


@pytest.mark.parametrize("fault", [None, "bucket", "lost", "extra", "replaced", "latest", "old-as-latest"])
def test_both_exact_reads_and_unversioned_get_must_agree(record, fault):
    first, second = restart._bodies(record["run"])
    data = {"first": first, "second": second}
    if fault == "lost":
        del data["first"]
    elif fault == "extra":
        data["extra"] = first
    elif fault == "replaced":
        data["first"] = second
    checked = []

    def head(key, version, size):
        assert key == record["key"] and size == len(data[version])
        checked.append(version)

    def exact(key, version, size, digest):
        assert key == record["key"] and size == len(data[version])
        if sha256(data[version]).hexdigest() != digest:
            raise ValueError("checksum mismatch")

    def latest(**kwargs):
        assert kwargs == {"Bucket": record["bucket"], "Key": record["key"]}
        return dict(Body=BytesIO(first if fault == "old-as-latest" else second),
                    VersionId="first" if fault == "latest" else "second", ContentLength=len(second))

    store = SimpleNamespace(bucket="other" if fault == "bucket" else record["bucket"],
                            versions=lambda key: list(reversed(data)), confirm_version=head, exact=exact,
                            client=SimpleNamespace(get_object=latest))
    if fault:
        with pytest.raises(ValueError):
            restart._versions(store, record)
    else:
        assert restart._versions(store, record) == 2 and checked == ["first", "second"]


def test_probe_rejects_other_connection_files_before_opening_a_client(tmp_path):
    (tmp_path / restart.PROBE).touch()
    pg, s3 = tmp_path / "db-conn", tmp_path / "s3-conn"
    info = f"host={tmp_path / 'socket'} port=5432 dbname=postgres"
    pg.write_text(info)
    settings = dict(endpoint_url="http://127.0.0.1:8333", region="test", bucket=restart.BUCKET,
                    access_key_id="unused", secret_access_key="unused")
    s3.write_text(json.dumps(settings))
    assert restart._connections(tmp_path) == (info, s3)
    for changed in (dict(bucket="foreign"), dict(endpoint_url="http://example.invalid"), dict(worker_endpoint_url="")):
        s3.write_text(json.dumps(dict(settings, **changed)))
        with pytest.raises(ValueError):
            restart._connections(tmp_path)
    s3.write_text(json.dumps(settings))
    pg.write_text(info.replace("dbname=postgres", "dbname=other"))
    with pytest.raises(ValueError):
        restart._connections(tmp_path)
