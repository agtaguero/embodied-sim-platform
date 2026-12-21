"""Verify only the disposable service runner's restart probe, without a writer or inherited clients."""

from contextlib import closing
from hashlib import sha256
import json
import re
import sys

from .local_regression import encode


BUCKET = "sim-test-pilot"
START = "(extract(epoch from pg_postmaster_start_time()) * 1000000)::bigint"
PROBE = "before-restart.json"


def _bodies(run):
    return [(run + suffix).encode() for suffix in ("-first", "-other")]


def _record(run, started, versions):
    from local_platform.cluster_execution.artifact_store.storage import version_identity

    if (not re.fullmatch("[a-f0-9]{32}", run) or type(started) is not int or started <= 0
            or len(versions) != 2 or versions[0] == versions[1]):
        raise ValueError("Invalid restart marker or retained versions")
    return dict(run=run, postgres_start_us=started, bucket=BUCKET, key=f"probe/{run}/object",
                objects=[dict(version=version_identity(version), size=len(body), sha256=sha256(body).hexdigest())
                         for version, body in zip(versions, _bodies(run), strict=True)])


def seed(work, client, sql, run):
    """Called only in the new, empty test database and bucket before either process stops."""
    if not re.fullmatch("[a-f0-9]{32}", run):
        raise ValueError("Invalid restart probe ID")
    sql(f"CREATE TABLE public.pilot(id int primary key, run_id text not null); "
        f"INSERT INTO public.pilot VALUES (1729, '{run}')")
    started = int(sql(f"SELECT {START}"))
    versions = [client.put_object(Bucket=BUCKET, Key=f"probe/{run}/object", Body=body)["VersionId"]
                for body in _bodies(run)]
    raw = encode(_record(run, started, versions))
    with (work / PROBE).open("xb") as out:
        out.write(raw)
    return sha256(raw).hexdigest()


def _load(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Pre-restart probe digest changed")
    record = json.loads(raw)
    versions = [obj["version"] for obj in record["objects"]]
    if encode(_record(record["run"], record["postgres_start_us"], versions)) != raw:
        raise ValueError("Unexpected pre-restart probe content")
    return record


def _database(rows, record, restarted):
    marker, run, started = rows[0] if len(rows) == 1 else (None, None, None)
    before = record["postgres_start_us"]
    if (marker != 1729 or run != record["run"] or type(started) is not int
            or not (started > before if restarted else started == before)):
        raise ValueError("Unexpected PostgreSQL marker or process start")
    return dict(postgres_marker=marker, previous_start_us=before, postgres_start_us=started)


def _versions(store, record):
    key, objects = record["key"], record["objects"]
    if store.bucket != record["bucket"] or sorted(store.versions(key)) != sorted(o["version"] for o in objects):
        raise ValueError("Unexpected bucket or retained versions")
    for item in objects:
        store.confirm_version(key, item["version"], item["size"])
        store.exact(key, item["version"], item["size"], item["sha256"])
    latest = objects[-1]
    response = store.client.get_object(Bucket=store.bucket, Key=key)
    with closing(response["Body"]) as body:
        if (response.get("VersionId") != latest["version"] or response["ContentLength"] != latest["size"]
                or sha256(body.read(latest["size"] + 1)).hexdigest() != latest["sha256"]):
            raise ValueError("Unexpected latest object version")
    return len(objects)


def _missing(store, key):
    from botocore.exceptions import ClientError

    try:
        response = store.client.get_object(Bucket=store.bucket, Key=key + "-missing")
    except ClientError as exc:
        status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
        if status != 404:
            raise
        return status
    response["Body"].close()
    raise ValueError("Missing object unexpectedly readable")


def _connections(work):
    pg, s3 = work / "db-conn", work / "s3-conn"
    if any(p.resolve() != p or not p.is_file() for p in (pg, s3, work / PROBE)):
        raise ValueError("Use the disposable runner's own connections and probe")
    conninfo = pg.read_text().strip()
    settings = json.loads(s3.read_bytes())
    if (conninfo != f"host={work / 'socket'} port=5432 dbname=postgres"
            or set(settings) != {"endpoint_url", "region", "bucket", "access_key_id", "secret_access_key"}
            or settings["endpoint_url"] != "http://127.0.0.1:8333" or settings["bucket"] != BUCKET):
        raise ValueError("Expected the isolated Unix socket and local test bucket")
    return conninfo, s3


def readback(work, digest, *, restarted):
    import psycopg
    from local_platform.cluster_execution.artifact_store.storage import S3Versions

    conninfo, s3 = _connections(work)
    record = _load(work / PROBE, digest)
    with psycopg.connect(conninfo, options="-c default_transaction_read_only=on", connect_timeout=5) as db:
        proof = _database(db.execute(f"SELECT id, run_id, {START} FROM public.pilot").fetchall(), record, restarted)
    with closing(S3Versions(s3, allow_http=True)) as store:
        proof.update(probe_sha256=digest, versions=_versions(store, record), missing_status=_missing(store, record["key"]))
    return proof


if __name__ == "__main__":
    from .regression_checks import WORK, isolated
    from .regression_services import INPUTS

    isolated(INPUTS, initialized=True)
    pin, = sys.argv[1:]
    sys.stdout.buffer.write(encode(readback(WORK, pin, restarted=True)))
