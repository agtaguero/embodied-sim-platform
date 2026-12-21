"""Disposable PostgreSQL and versioned object storage in the isolated regression runner."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from .regression_service_inputs import PG_BIN, PG_SHARE


BUCKET = "sim-test-pilot"
KEY = "probe/object"
BODIES = (b"regression probe", b"second object version")


def _private(path, payload):
    with path.open("x") as out:
        out.write(payload)


@contextmanager
def _postgres(work, env):
    directory = work / "db"
    control = [work / PG_BIN / "pg_ctl", "-D", directory, "-w"]
    subprocess.run([*control, "-l", work / "pg.log", "start"], env=env, check=True, timeout=65,
                   stdout=subprocess.DEVNULL)
    try:
        def sql(statement):
            return subprocess.check_output([work / PG_BIN / "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
                                            "-c", statement], env=env, text=True, timeout=40).strip()
        if sql("SHOW server_version_num") != "160016" or sql("SHOW listen_addresses"):
            raise ValueError("Expected the pinned PostgreSQL on a private Unix socket")
        yield sql
    finally:
        subprocess.run([*control, "-m", "fast", "stop"], env=env, check=True, timeout=65, stdout=subprocess.DEVNULL)


@contextmanager
def _objects(work, settings, *, replica=False):
    import boto3
    from botocore.config import Config

    data = work / ("replica" if replica else "store")
    port = 8334 if replica else 8333
    if settings["endpoint_url"] != f"http://127.0.0.1:{port}" or data.resolve() != data or not data.is_dir():
        raise ValueError("Unexpected disposable store directory or endpoint")
    args = [work / "usr/bin/weed", "mini", "-dir=" + str(data), "-ip=127.0.0.1", "-ip.bind=127.0.0.1",
            "-master.volumeSizeLimitMB=128", "-master.volumePreallocate=false", "-volume.max=24",
            "-master.telemetry=false", "-webdav=false", "-admin.ui=false", "-s3=true", f"-s3.port={port}",
            "-s3.config=" + str(work / "s3.json"), "-s3.autoCreateBucket=false", "-s3.iam=false",
            "-s3.port.iceberg=0", "-s3.port.lance=0"]
    if replica:
        # Mini uses separate HTTP and gRPC servers for its data and administrative services.
        args.extend(["-master.port=9454", "-master.port.grpc=19454", "-volume.port=8359", "-volume.port.grpc=18359",
                     "-filer.port=8898", "-filer.port.grpc=18898", "-s3.port.grpc=18334", "-admin.port=23746",
                     "-admin.port.grpc=33746", "-admin.port.legacy=0"])
    env = dict(os.environ, HOME=str(data), GOMEMLIMIT="2GiB", GOMAXPROCS="3")
    with (work / "store.log").open("ab") as log:
        proc = subprocess.Popen(args, cwd=data, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            deadline = time.monotonic() + 65
            while True:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise ValueError("Temporary versioned storage did not start")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            config = Config(signature_version="s3v4", s3={"addressing_style": "path"},
                            retries={"total_max_attempts": 1}, connect_timeout=3, read_timeout=32)
            with closing(boto3.client("s3", region_name=settings["region"], endpoint_url=settings["endpoint_url"],
                                      aws_access_key_id=settings["access_key_id"], config=config,
                                      aws_secret_access_key=settings["secret_access_key"])) as client:
                yield client
            if proc.poll() is not None:
                raise ValueError("Temporary versioned storage exited during regression")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise


def _readback(client, versions):
    from botocore.exceptions import ClientError

    rows = client.list_object_versions(Bucket=BUCKET, Prefix=KEY)["Versions"]
    if (len(versions) != len(BODIES) or len(set(versions)) != len(BODIES)
            or any(not version or version == "null" for version in versions)
            or client.get_bucket_versioning(Bucket=BUCKET).get("Status") != "Enabled"
            or {row["VersionId"] for row in rows} != set(versions)):
        raise ValueError("Expected two distinct retained object versions")
    for version, body in zip(versions, BODIES, strict=True):
        result = client.get_object(Bucket=BUCKET, Key=KEY, VersionId=version)
        if (result["Body"].read() != body or result["VersionId"] != version
                or client.head_object(Bucket=BUCKET, Key=KEY, VersionId=version)["ContentLength"] != len(body)):
            raise ValueError("Stored version differs from the original bytes")
    if client.get_object(Bucket=BUCKET, Key=KEY)["Body"].read() != BODIES[-1]:
        raise ValueError("Latest version does not match")
    try:
        client.get_object(Bucket=BUCKET, Key=KEY + "-missing")
    except ClientError as exc:
        status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
        if status != 404:
            raise
        return dict(versions=len(rows), missing_status=status)
    else:
        raise ValueError("Missing object unexpectedly readable")


@contextmanager
def _restarted_objects(work, settings, versions, proof):
    with _objects(work, settings) as client:
        after = _readback(client, versions)
        proof.update(after)
        yield
        if _readback(client, versions) != after:
            raise ValueError("Object markers changed during regression")


@contextmanager
def persistence(work):
    """Initialize only the new test directory. Verify the same bytes across a full process restart."""
    socket_dir = work / "socket"
    socket_dir.mkdir(mode=0o700)
    (work / "store").mkdir()
    pg = dict(PG_BINDIR=str(work / PG_BIN), PG_SHAREDIR=str(work / PG_SHARE),
              LD_LIBRARY_PATH=str(work / "deplibs"))
    env = dict(os.environ, **pg, PGHOST=str(socket_dir), PGPORT="5432", PGDATABASE="postgres",
               PATH=pg["PG_BINDIR"] + ":" + os.environ["PATH"])
    subprocess.run([Path(pg["PG_BINDIR"]) / "initdb", "-D", work / "db", "-L", pg["PG_SHAREDIR"], "--no-locale",
                    "-E", "UTF8", "--auth-local=peer", "--auth-host=scram-sha-256"],
                   stdout=subprocess.DEVNULL, env=env, check=True, timeout=60)
    with (work / "db/postgresql.conf").open("a") as f:
        f.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{socket_dir}'\n"
                "unix_socket_permissions = 0700\nport = 5432\nshared_buffers = '96MB'\n")
    _private(work / "db-conn", f"host={socket_dir} port=5432 dbname=postgres\n")
    access, secret = secrets.token_hex(10), secrets.token_hex(28)
    config = dict(name="test-only", credentials=[dict(accessKey=access, secretKey=secret)],
                  actions=["Admin", "Read", "Write", "List", "Tagging"])
    settings = dict(endpoint_url="http://127.0.0.1:8333", region="us-east-1", bucket=BUCKET,
                    access_key_id=access, secret_access_key=secret)
    _private(work / "s3.json", json.dumps(dict(identities=[config])))
    _private(work / "s3-conn", json.dumps(settings))
    with _postgres(work, env) as sql, _objects(work, settings) as client:
        sql("CREATE TABLE pilot(id int primary key); INSERT INTO pilot VALUES (1729)")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        versions = [client.put_object(Bucket=BUCKET, Key=KEY, Body=body)["VersionId"] for body in BODIES]
        _readback(client, versions)
    with _postgres(work, env) as sql:
        marker = sql("SELECT id FROM pilot")
        if marker != "1729":
            raise ValueError("PostgreSQL marker missing after restart")
        proof = dict(postgres_marker=int(marker))
        extra = dict(pg, SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE=str(work / "db-conn"),
                     SIM_PLATFORM_TEST_ARTIFACT_CREDENTIAL_FILE=str(work / "s3-conn"))
        # The recovery test owns both object processes after the first process has exited.
        yield extra, (access, secret), proof, _restarted_objects(work, settings, versions, proof)
        proof["remaining_databases"] = int(sql("SELECT count(*) FROM pg_database WHERE datname LIKE 'sim_test_%'"))
        if sql("SELECT id FROM pilot") != marker or proof["remaining_databases"]:
            raise ValueError("Temporary databases remain or the database marker changed")
