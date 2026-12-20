"""Disk pressure can evict only reconstructible revisions without active readers."""

import errno

import pytest

from tests.control_plane import test_postgres_artifacts as artifacts

base_rig = artifacts.base_rig
controllers = artifacts.controllers
objects = artifacts.objects


def test_live_revision_survives_eviction_and_rehydrates_from_its_original_version(
        postgres_credentials, controllers, objects, tmp_path, monkeypatch):
    from local_platform.cluster_execution.artifact_store.cache import pin_revision
    from local_platform.cluster_execution.artifact_store.materialize import import_files, materialize
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore, parse_ref
    from local_platform.migration.importer import activate

    activate(postgres_credentials[0], empty=True)
    store = ArtifactStore(controllers[0].store, objects[1])
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", "100")
    root = tmp_path / "object-cache"
    refs = [import_files(store, "default", "reader", key, {"frame": key.encode() * 40}, metadata={})["ref"]
            for key in ("a", "b", "c")]

    def pin(ref):
        return pin_revision(store, root, "default", ref, store.resolve("default", ref))

    # Existing directories from older binaries have no cache index.
    artifact, revision = parse_ref(refs[0], "default")
    old = materialize(store, "default", refs[0], root / artifact / str(revision))
    a, first = pin(refs[0])
    b, second = pin(refs[1])
    try:
        with pytest.raises(OSError) as full:
            pin(refs[2])
        assert full.value.errno == errno.ENOSPC and old == a
        second.close()
        c, third = pin(refs[2])
        with third:
            assert not b.exists() and (c / "frame").read_bytes() == b"c" * 40
            assert (a / "frame").read_bytes() == b"a" * 40
    finally:
        first.close()
        second.close()
    rehydrated, last = pin(refs[1])
    with last:
        assert (rehydrated / "frame").read_bytes() == b"b" * 40


def test_cache_reserves_allocated_blocks_before_fetch(postgres_credentials, controllers, objects, tmp_path, monkeypatch):
    from local_platform.cluster_execution.artifact_store.cache import pin_revision
    from local_platform.cluster_execution.artifact_store.materialize import import_files
    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.migration.importer import activate

    activate(postgres_credentials[0], empty=True)
    store = ArtifactStore(controllers[0].store, objects[1])
    root = tmp_path / "objects"
    files = {f"episode/{i}/step": b"x" for i in range(12)}
    ref = import_files(store, "default", "reader", "small-files", files, metadata={})["ref"]
    manifest = store.resolve("default", ref)
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE", "32Ki")
    try:
        body, lock = pin_revision(store, root, "default", ref, manifest)
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        lock.close()
        pytest.fail(f"Cache admitted 12 bytes that occupy {sum(p.stat().st_blocks * 512 for p in root.rglob('*'))} disk bytes")
    assert sum(p.stat().st_blocks * 512 for p in [root, *root.rglob("*")]) <= 32768


def test_filesystem_recovery_directory_is_preserved(tmp_path):
    from local_platform.cluster_execution.artifact_store.cache import adopt_existing

    entries = tmp_path / ".entries"
    entries.mkdir()
    record = tmp_path / "lost+found" / "recovered-inode"
    record.parent.mkdir()
    record.write_bytes(b"preserve")
    adopt_existing(tmp_path, entries)
    assert record.read_bytes() == b"preserve" and list(entries.iterdir()) == []


@pytest.mark.parametrize("already_adopted", [False, True])
def test_adopting_a_sparse_revision_preserves_operator_files_and_reserves_its_size(tmp_path, monkeypatch, already_adopted):
    import os
    from uuid import uuid4
    from local_platform.cluster_execution.artifact_store import cache

    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_LIMIT_BYTES", str(64 * 1024**2))
    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_VOLUME_SIZE", "64Mi")
    entries = tmp_path / ".entries"
    entries.mkdir()
    marker = tmp_path / "README"
    marker.write_text("Local operator note")
    series = str(uuid4())
    body = tmp_path / series / "1"
    body.mkdir(parents=True)
    with (body / "frames").open("wb") as f:
        f.write(b"frame")
        f.truncate(512 * 1024)
    size = (body / "frames").stat().st_size
    block = os.statvfs(tmp_path).f_frsize
    entry = entries / (series + "@1")
    if already_adopted:
        cache.create_entry(entry, size, cache.allocated_bytes(body) + 7 * block)
    cache.adopt_existing(tmp_path, entries)
    cache.release_space(tmp_path, entries, entries / (str(uuid4()) + "@1"), 1024, 8 * block)
    assert int((entry / "allocation").read_text()) >= size
    assert marker.read_text() == "Local operator note" and list(entries.iterdir()) == [entry]
    assert (body / "frames").stat().st_size == size


def test_pending_cache_space_excludes_blocks_already_written(tmp_path, monkeypatch):
    import fcntl
    import os
    from uuid import uuid4
    from local_platform.cluster_execution.artifact_store import cache

    entries = tmp_path / ".entries"
    entries.mkdir()
    entry = entries / (str(uuid4()) + "@1")
    size = 2 * 1024**2
    planned = cache.allocation_budget([{"path": "video", "size_bytes": size}], os.statvfs(tmp_path).f_frsize)
    cache.create_entry(entry, size, planned)
    staging = entry / "staging"
    staging.mkdir()
    (staging / "video").write_bytes(b"x" * 1024**2)
    monkeypatch.setattr(cache, "limits", lambda _: (4 * size, 5 * size, size * 3 // 4))
    with (entry / "pin").open("a+b") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH)
        cache.release_space(tmp_path, entries, entries / (str(uuid4()) + "@1"), 1024, 16384)
        assert (staging / "video").stat().st_size == 1024**2


def test_only_abandoned_index_records_of_known_layout_are_recovered(tmp_path):
    from local_platform.cluster_execution.artifact_store.cache import index_lock, recover_index

    entries = tmp_path / ".entries"
    entries.mkdir()
    incomplete = entries / ".new-a1b2c3d4"
    incomplete.mkdir()
    (incomplete / "size").write_text("12")
    other = entries / ".new-a2b3c4d5"
    other.mkdir()
    (other / "foreign-file").write_bytes(b"keep")
    with index_lock(tmp_path):
        recover_index(tmp_path, entries)
    assert not incomplete.exists() and (other / "foreign-file").read_bytes() == b"keep"


def test_imported_export_download_uses_the_retained_version(
    postgres_credentials, controllers, objects, tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
    from local_platform.generation_control.api import mount_generation_api
    from local_platform.generation_control.records import GenerationRecords
    from local_platform.migration import artifacts as migration, importer
    from local_platform.migration.snapshot import capture, write_document
    from local_platform.runs.repository import Store

    store = ArtifactStore(controllers[0].store, objects[1])
    source, vault, cache = tmp_path / "old", tmp_path / "vault", tmp_path / "cache"
    Store(source).db.close()
    identifier = "export-" + uuid4().hex
    body = b"historical archive"
    directory = source / "generation" / "exports"
    directory.mkdir(parents=True)
    (directory / (identifier + ".zip")).write_bytes(body)
    write_document(directory / (identifier + ".json"), {
        "id": identifier, "dataset_id": "past", "format": "lerobot_v3",
        "extension": ".zip", "size_bytes": len(body), "dataset_sha256": "a" * 64,
    })
    snapshot = capture(source, vault)
    importer.import_snapshot(postgres_credentials[0], vault)
    from local_platform.migration.materialize import materialize as hydrate
    files = tmp_path / "bound-controller"
    hydrate(vault, files)
    importer.activate(postgres_credentials[0], source_id=snapshot["source_id"], source=source, vault=vault, current_files=files)
    migration.import_snapshot(store, vault)

    monkeypatch.setenv("SIM_PLATFORM_OBJECT_CACHE_ROOT", str(cache))
    root = store.domain_files.root / "generation"
    app = FastAPI()
    service = SimpleNamespace(root=root, domain_files=store.domain_files, records=GenerationRecords(root))
    mount_generation_api(app, service)
    path = root / "exports" / (identifier + ".zip")
    url = "/api/dataset-exports/" + identifier
    with TestClient(app) as client:
        response = client.get(url, headers={"Range": "bytes=1-4"})
        assert response.status_code == 206 and response.content == body[1:5]
        row, = store.domain_files.lookup(store.domain_files.name(path))
        member = store.domain_files._entry(row)
        storage = store.objects
        storage.client.put_object(Bucket=storage.bucket, Key=member["object_key"], Body=b"later")
        assert client.get(url).content == body
        storage.client.delete_object(Bucket=storage.bucket, Key=member["object_key"], VersionId=member["version_id"])
        assert client.get(url).status_code == 409
    assert not path.exists() and not path.with_suffix(".json").exists()
