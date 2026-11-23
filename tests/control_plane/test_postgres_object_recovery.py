"""Joint recovery requires the same provider versions as the restored business rows."""

import json

import pytest

from tests.control_plane import test_postgres_artifacts as artifacts

base_rig = artifacts.base_rig
controllers = artifacts.controllers
objects = artifacts.objects


def test_restore_verifies_versions_again_before_admission(postgres_credentials, empty_postgres_target,
                                                           controllers, objects, tmp_path, monkeypatch):
    from botocore.exceptions import ClientError
    from local_platform.cluster_execution.artifact_store.garbage import discard_upload
    from local_platform.cluster_execution.artifact_store.materialize import import_files
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.migration.importer import activate
    from local_platform.migration.postgres_backup import backup, restore, resume
    from local_platform.migration.reverse import freeze_target
    from local_platform.persistence.freeze import claim_application_root
    from local_platform.persistence.postgres import connect

    db = postgres_credentials[0]
    secret, storage = objects
    store = ArtifactStore(controllers[0].store, storage)
    activate(db, empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_ARTIFACT_ALLOW_HTTP", "1")
    monkeypatch.delenv("SIM_PLATFORM_ARTIFACT_CREDENTIAL_FILE", raising=False)
    source = tmp_path / "cold-control"
    source.mkdir()
    claim_application_root(source).close()
    item = import_files(store, "default", "owner", "frozen", {"model/manifest.txt": b"original"}, metadata={"run": "one"})
    pending = store.open_upload("default", "owner", "in-flight", [])
    with pytest.raises(RuntimeError, match="Drain"):
        freeze_target(db, source)
    discard_upload(store, pending["upload_id"], "default", "owner")
    freeze_target(db, source)
    vault = tmp_path / "vault"
    with pytest.raises(RuntimeError, match="credential"):
        backup(db, source, vault)
    assert not vault.exists()
    receipt = backup(db, source, vault, object_credential=secret)
    assert receipt["object_revisions"] == 1
    revision, = json.loads((vault / "recovery.json").read_bytes())["object_revisions"]
    file, = revision["files"]
    assert revision["ref"] == item["ref"] and file["size_bytes"] == 8
    later = storage.client.put_object(Bucket=storage.bucket, Key=file["object_key"], Body=b"replaced")["VersionId"]
    assert later != file["version_id"]
    restored = tmp_path / "restored"
    with pytest.raises(RuntimeError, match="credential"):
        restore(empty_postgres_target, vault, restored)
    assert not restored.exists()
    assert restore(empty_postgres_target, vault, restored, object_credential=secret)["sha256"] == receipt["sha256"]
    storage.client.delete_object(Bucket=storage.bucket, Key=file["object_key"], VersionId=file["version_id"])
    with pytest.raises((ClientError, ValueError)):
        resume(empty_postgres_target, vault, restored, object_credential=secret)
    with connect(empty_postgres_target) as recovered_db:
        assert recovered_db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone() == ("FROZEN",)
