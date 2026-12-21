"""Explicit service-runner check only. No other test may own these loopback processes."""

from contextlib import ExitStack, closing
from errno import ECONNREFUSED
from hashlib import sha256
import json
import os
import shutil
import socket

import pytest

from scripts.dev import regression_persistence as site
from scripts.dev.regression_checks import WORK, isolated
from scripts.dev.regression_services import INPUTS
from tests.control_plane import test_postgres_object_recovery as recovery

base_rig = recovery.base_rig
controllers = recovery.controllers


@pytest.fixture(scope="session", autouse=True)
def disposable_site():
    # Run before even the first temporary database fixture.
    isolated(INPUTS, initialized=True)
    for key, filename in (("POSTGRES", "db-conn"), ("ARTIFACT", "s3-conn")):
        path = WORK / filename
        if (os.environ.get(f"SIM_PLATFORM_TEST_{key}_CREDENTIAL_FILE") != str(path)
                or path.resolve() != path or not path.is_file()):
            raise ValueError("Expected the isolated runner's temporary connections")
    if (WORK / "replica").exists() or (WORK / "store").resolve() != WORK / "store":
        raise ValueError("Unexpected disposable recovery directory")


def _offline():
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(("127.0.0.1", 8333)) == ECONNREFUSED


def _copy_store(source, replica):
    # Both directories live on the container's small tmpfs. Copy only a stopped test store.
    files = {}
    for item in source.rglob("*"):
        if item.is_symlink() or not (item.is_dir() or item.is_file()):
            raise ValueError("Non-regular test store entry")
        if item.is_file():
            files[item.relative_to(source)] = item.stat().st_size
    total = sum(files.values())
    if not 0 < total < 1024**3 or shutil.disk_usage(source).free < 2 * total:
        raise ValueError("Unexpected test store size or insufficient scratch space")
    shutil.copytree(source, replica, copy_function=shutil.copyfile)
    for path in files:
        original, copy = source / path, replica / path
        assert not original.samefile(copy)
        assert sha256(original.read_bytes()).digest() == sha256(copy.read_bytes()).digest()


def _canary(client):
    reply = client.get_object(Bucket=site.BUCKET, Key="independence")
    with closing(reply["Body"]) as stream:
        return reply["VersionId"], stream.read()


def test_joint_recovery_without_primary(postgres_credentials, empty_postgres_target, controllers, tmp_path,
                                        monkeypatch, record_testsuite_property):
    from local_platform.cluster_execution.artifact_store.storage import S3Versions

    _offline()
    first, second = WORK / "s3-conn", WORK / "replica-conn"
    settings = json.loads(first.read_bytes())
    assert settings["bucket"] == site.BUCKET
    copied = dict(settings, endpoint_url="http://127.0.0.1:8334")
    site._private(second, json.dumps(copied))
    with ExitStack() as stack:
        primary = stack.enter_context(ExitStack())
        primary.enter_context(site._objects(WORK, settings))
        storage = stack.enter_context(closing(S3Versions(first, allow_http=True)))

        def snapshot_store():
            primary.close()
            _offline()
            _copy_store(WORK / "store", WORK / "replica")
            original = primary.enter_context(site._objects(WORK, settings))
            duplicate = stack.enter_context(site._objects(WORK, copied, replica=True))
            # Different URLs alone cannot establish independence. Write different bytes under the same key.
            expected = []
            for client, data in ((original, b"source"), (duplicate, b"copy")):
                version = client.put_object(Bucket=site.BUCKET, Key="independence", Body=data)["VersionId"]
                assert version and version != "null"
                expected.append((version, data))
            assert [_canary(original), _canary(duplicate)] == expected

            def disconnect():
                primary.close()
                _offline()
                assert _canary(duplicate) == expected[1]

            return second, disconnect

        count = recovery._joint_restore(postgres_credentials, empty_postgres_target, controllers, (first, storage),
                                        tmp_path, monkeypatch, snapshot_store=snapshot_store)
        _offline()
        record_testsuite_property("independent_revisions", count)
