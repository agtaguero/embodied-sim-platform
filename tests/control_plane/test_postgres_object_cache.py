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
