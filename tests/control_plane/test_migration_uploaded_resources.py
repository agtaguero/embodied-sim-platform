"""Checked resource bytes must survive the forward SQLite handoff."""

from contextlib import closing
from hashlib import sha256
import shutil
import sqlite3

import pytest

from local_platform.migration import files, snapshot
from local_platform.migration.materialize import materialize
from local_platform.persistence import freeze
from local_platform.resource_files.service import ResourceFileService
from local_platform.resources.service import ResourceService
from tests.resources.test_resource_files import XML, asset


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "sqlite")
    root = tmp_path / "source"
    root.mkdir()
    with closing(sqlite3.connect(root / "platform.sqlite3")) as db:
        db.execute("PRAGMA user_version=1")
    return root


def upload(service, record, data=XML):
    ids = record["resource_id"], record["version_id"]
    item, stream = service.begin_upload(*ids, "scene.xml")
    with stream:
        stream.write(data)
        service.finish_upload(*ids, item, stream, len(data), sha256(data).hexdigest())
    return service.root / item["sha256"]


@pytest.mark.parametrize("fault", ["external", "missing", "corrupt", "unchecked-corrupt", "format"])
def test_missing_or_changed_upload_does_not_freeze_the_source(source, tmp_path, fault):
    vault = tmp_path / "vault"
    volume = tmp_path / "external" if fault == "external" else None
    with closing(ResourceService(source)) as resources:
        service = ResourceFileService(resources, source, blob_root=volume)
        record = resources.create(asset(format="other" if fault == "format" else "mjcf"))
        ids = record["resource_id"], record["version_id"]
        blob = upload(service, record)
        if fault != "unchecked-corrupt":
            report = service.check(*ids)
            assert report["integrity"] == "passed"
            if fault == "format":
                assert report["status"] == "unsupported"
        if fault == "external":
            # Identical bytes elsewhere in the vault cannot satisfy this path binding.
            (source / "runs").mkdir()
            (source / "runs/mirror").write_bytes(XML)
        elif fault in {"missing", "format"}:
            blob.unlink()
            resources.new_version(*ids, asset({"scene.xml": b"<mujoco/>"}))
        else:
            blob.write_bytes(b"x" * len(XML))
            if fault == "corrupt":
                assert service.check(*ids)["integrity"] == "failed"
    with pytest.raises(ValueError, match="resources/blobs"):
        snapshot.capture(source, vault)
    assert not (vault / "snapshot.json").exists() and not (source / freeze.MARKER).exists()
    if volume:
        assert blob.read_bytes() == XML
        target = source / "resources/blobs"
        target.mkdir()
        shutil.copyfile(blob, target / blob.name)
        fixed = snapshot.capture(source, vault)
        assert {row["path"] for row in fixed["files"]} == {"resources/blobs/" + blob.name, "runs/mirror"}


def test_metadata_only_and_retired_versions_do_not_require_a_blob(source, tmp_path):
    with closing(ResourceService(source)) as resources:
        service = ResourceFileService(resources, source)
        pending = resources.create(asset({"scene.xml": b"<mujoco/>"}))
        assert service.check(pending["resource_id"], pending["version_id"])["integrity"] == "failed"
        old = resources.create(asset())
        upload(service, old)
        assert service.check(old["resource_id"], old["version_id"])["integrity"] == "passed"
        resources.delete(old["resource_id"])
        plan = service.gc.preview()
        assert service.gc.execute(plan["id"], plan["sha256"])["removed_bytes"] == len(XML)
        # An interrupted request can reserve its digest without publishing a file.
        item, stream = service.begin_upload(pending["resource_id"], pending["version_id"], "scene.xml")
        with stream:
            service.gc.reserve_blob(stream.name, item["sha256"])
    manifest = snapshot.capture(source, tmp_path / "vault")
    assert not manifest["files"]
    assert manifest["databases"]["resources"]["tables"]["resource_deletions"]["count"] == 1


def test_deduplicated_versions_cold_read_the_checked_file_after_hydration(source, tmp_path, monkeypatch):
    vault, target = tmp_path / "vault", tmp_path / "restored"
    with closing(ResourceService(source)) as resources:
        service = ResourceFileService(resources, source)
        first = resources.create(asset())
        blob = upload(service, first)
        second = resources.copy(first["resource_id"], "Copy")
        for record in (first, second):
            assert service.check(record["resource_id"], record["version_id"])["integrity"] == "passed"
        resources.new_version(first["resource_id"], first["version_id"], asset({"scene.xml": b"<mujoco/>"}))
    opened = []
    original = files.regular_stream

    def observe(path):
        if path == blob:
            opened.append(path)
        return original(path)

    monkeypatch.setattr(files, "regular_stream", observe)
    manifest = snapshot.capture(source, vault)
    assert opened == [blob]
    assert manifest["files"] == [
        {"kind": "artifact", "path": "resources/blobs/" + blob.name, "sha256": blob.name, "bytes": len(XML)}
    ]
    materialize(vault, target)
    db = manifest["databases"]["resources"]
    shutil.copyfile(vault / db["snapshot"], target / db["source"])
    with closing(ResourceService(target)) as restored:
        reader = ResourceFileService(restored, target)
        for record in (first, second):
            assert reader.status(record["resource_id"], record["version_id"])["complete"]
        with reader.open_verified(first["data"]["files"][0]) as stream:
            assert stream.read() == XML


@pytest.mark.parametrize("fault", ["omitted", "size", "kind", "duplicate"])
def test_inconsistent_checked_upload_cannot_be_reused(source, tmp_path, fault):
    vault = tmp_path / "vault"
    with closing(ResourceService(source)) as resources:
        service = ResourceFileService(resources, source)
        record = resources.create(asset())
        upload(service, record)
        assert service.check(record["resource_id"], record["version_id"])["integrity"] == "passed"
    # Model an older seal whose own digest is correct but whose mapping is incomplete.
    manifest = snapshot.capture(source, vault)
    manifest.pop("sha256")
    (row,) = manifest["files"]
    if fault == "omitted":
        manifest["files"].clear()
    elif fault == "size":
        row["bytes"] += 1
    elif fault == "kind":
        row["kind"] = "document"
    else:
        manifest["files"].append(row)
    manifest["sha256"] = sha256(snapshot.encoded(manifest)).hexdigest()
    snapshot.write_document(vault / "snapshot.json", manifest)
    with pytest.raises(ValueError, match="resources/blobs"):
        snapshot.capture(source, vault)
    with pytest.raises(ValueError, match="resources/blobs"):
        materialize(vault, tmp_path / "restored")
    assert not (tmp_path / "restored").exists() and (source / freeze.MARKER).is_file()
