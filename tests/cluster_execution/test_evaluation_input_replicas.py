import os
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifact_store import evaluation_inputs


def test_verified_replica_rejects_changed_files_versions_and_writable_mount(tmp_path, monkeypatch):
    root = tmp_path / "inputs"
    model = root / "model"
    model.mkdir(parents=True)
    weights = model / "weights"
    weights.write_bytes(b"original")
    binding = {"ref": "fixture@1", "sha256": "a" * 64, "content_sha256": "b" * 64}
    seals = {"model": evaluation_inputs.replica_seal(model, "model", binding, "/app")}
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", "/app")
    with pytest.raises(ValueError, match="read-only"):
        evaluation_inputs.verify_replicas(root, {"model_inputs": binding}, seals, float("inf"))
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    evaluation_inputs.verify_replicas(root, {"model_inputs": binding}, seals, float("inf"))
    for changed in (dict(binding, ref="other@1"), dict(binding, sha256="c" * 64)):
        with pytest.raises(ValueError, match="verified object"):
            evaluation_inputs.verify_replicas(root, {"model_inputs": changed}, seals, float("inf"))
    previous = weights.stat()
    weights.write_bytes(b"modified")
    os.utime(weights, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    with pytest.raises(ValueError, match="filesystem identity"):
        evaluation_inputs.verify_replicas(root, {"model_inputs": binding}, seals, float("inf"))


def test_published_source_mounts_only_the_bound_directory_for_each_container():
    from local_platform.cluster_execution.executor import _mount_published_input

    def container(*mounts):
        return {"env": [], "volumeMounts": list(mounts)}

    init = container({"name": "execution-inputs", "mountPath": "/inputs", "readOnly": False})
    worker = container({"name": "execution-inputs", "mountPath": "/inputs", "readOnly": True},
                       {"name": "execution-inputs", "subPath": "source/assets", "mountPath": "/app/assets"})
    peer = container({"name": "execution-inputs", "subPath": "source/inventory", "mountPath": "/app/inventory"})
    pod = {"volumes": [], "initContainers": [init], "containers": [worker, peer]}
    _mount_published_input(pod, "formal-inputs", "source", "digest/source", "/inputs")
    assert pod["volumes"] == [{"name": "published-source", "persistentVolumeClaim": {
        "claimName": "formal-inputs", "readOnly": True}}]
    for member, paths in ((init, ["digest/source"]), (worker, ["digest/source/assets", "digest/source"]),
                          (peer, ["digest/source/inventory"])):
        mounts = [m for m in member["volumeMounts"] if m["name"] == "published-source"]
        assert [m["subPath"] for m in mounts] == paths and all(m["readOnly"] for m in mounts)


def test_qualification_reads_only_registered_complete_model_inventory(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from local_platform.cluster_execution.artifacts import digest, file_identity

    directory = tmp_path / "model"
    directory.mkdir()
    shard = directory / "weights"
    shard.write_bytes(b"approved weights")
    image_file = tmp_path / "python"
    image_file.write_bytes(b"image-owned")
    content = [{"path": "weights", **file_identity(shard)}]
    proof = [{"path": str(shard), **file_identity(shard)}, {"path": str(image_file), **file_identity(image_file)}]
    binding = {"ref": "asset@3", "sha256": "a" * 64, "content_sha256": digest(content),
               "size_bytes": shard.stat().st_size}
    mount = {**binding, "mount_root": str(directory), "layout_version": 1}
    args = (mount, proof, "/app")
    assert evaluation_inputs.qualified_model_paths(*args) == set()
    receipt = tmp_path / evaluation_inputs.MODEL_RECEIPT
    seal = evaluation_inputs.replica_seal(directory, "model", binding, "/app")
    receipt.write_text(json.dumps({"binding": binding, "directory": str(directory), "seal": seal}))
    with pytest.raises(ValueError, match="read-only"):
        evaluation_inputs.qualified_model_paths(*args)
    monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    assert evaluation_inputs.qualified_model_paths(*args) == {shard}
    assert evaluation_inputs.qualified_model_paths(mount, proof[1:], "/app") == set()
    assert evaluation_inputs.qualified_model_paths(mount, [dict(proof[0], sha256="0" * 64)], "/app") == set()
    with pytest.raises(ValueError, match="duplicate"):
        evaluation_inputs.qualified_model_paths(mount, [proof[0], proof[0]], "/app")
    before = shard.stat()
    shard.write_bytes(b"different bytes!")
    os.utime(shard, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="verified model replica"):
        evaluation_inputs.qualified_model_paths(*args)


def test_replica_publisher_reads_the_pinned_version_before_issuing_a_seal(tmp_path):
    from hashlib import sha256
    from local_platform.migration.evaluation_inputs import publish_replica

    data = b"verified weights"
    sha = sha256(data).hexdigest()
    row = dict(path="nested/shard", sha256=sha, size_bytes=len(data), object_key="weight", version_id="first")
    profile = SimpleNamespace(model_artifact={"ref": "asset@1", "sha256": "b" * 64})
    config = SimpleNamespace(profiles={"policy": profile}, runtime_root="/app")
    class Store:
        def resolve(self, project, ref, *, candidate=None):
            assert (project, ref) == ("default", "asset@1")
            return {"sha256": "b" * 64, "files": [row]}
        def exact(self, key, version, size, checksum, *, output):
            assert (key, version, size, checksum) == ("weight", "first", len(data), sha)
            output.write(data)
    store = Store()
    store.objects = store
    first = publish_replica(store, config, "policy", "model", tmp_path)
    assert publish_replica(store, config, "policy", "model", tmp_path) == first
    (tmp_path / ("b" * 64) / "nested/shard").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="differs from its frozen file inventory"):
        publish_replica(store, config, "policy", "model", tmp_path)


@pytest.mark.parametrize("area", ["source", "model"])
def test_existing_replica_can_be_verified_without_staging_or_object_download(tmp_path, monkeypatch, area):
    from hashlib import sha256
    from local_platform.cluster_execution.artifacts import digest
    from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE
    from local_platform.migration.evaluation_inputs import publish_replica

    data = b"stable input"
    name = ARCHIVE if area == "source" else "weights"
    # The source archive and its unpacked tree have different identities.
    encoded = b"fixture-zip" if area == "source" else data
    row = dict(path=name, sha256=sha256(encoded).hexdigest(), size_bytes=len(encoded))
    binding = {"ref": "asset@1", "sha256": "b" * 64}
    root = tmp_path / binding["sha256"]
    if area == "source":
        binding.update(layout="robocasa-native/pretrain-v4", expanded_bytes=len(data), file_count=1)
        root /= "source"
    root.mkdir(parents=True)
    path = root / "weights"
    path.write_bytes(data)
    profile = SimpleNamespace(**{area + "_artifact": binding})
    config = SimpleNamespace(profiles={"policy": profile}, runtime_root="/app", evaluation_input_replicas={})
    fixed = dict(binding, size_bytes=len(encoded), content_sha256=digest([row]))
    expected = evaluation_inputs.replica_seal(root, area, fixed, config.runtime_root)
    revision = dict(sha256=binding["sha256"], files=[row])
    store = SimpleNamespace(objects=object(), resolve=lambda project, ref: revision)
    monkeypatch.setattr("tempfile.TemporaryDirectory", lambda **kw: pytest.fail("unexpected scratch allocation"))

    def verify():
        return publish_replica(store, config, "policy", area, tmp_path, verify_only=True)

    with pytest.raises(ValueError, match="registered seal"):
        verify()
    config.evaluation_input_replicas["policy"] = {area: expected}
    assert verify()["seal"] == expected
    revision["sha256"] = "d" * 64
    with pytest.raises(ValueError, match="registered revision"):
        verify()
    revision["sha256"] = binding["sha256"]
    config.runtime_root = "/changed"
    with pytest.raises(ValueError, match="registered seal"):
        verify()
    config.runtime_root = "/app"
    path.write_bytes(b"x" * len(data))
    with pytest.raises(ValueError, match="registered seal"):
        verify()
    assert path.read_bytes() == b"x" * len(data)
    path.unlink()
    with pytest.raises(ValueError, match="empty"):
        verify()
    root.rmdir()
    with pytest.raises(ValueError, match="missing"):
        verify()
    assert not root.exists()


@pytest.mark.parametrize("area", ["source", "model"])
def test_replica_publisher_checks_free_bytes_before_downloading(tmp_path, monkeypatch, area):
    from local_platform.cluster_execution.artifact_store.source_layout import ARCHIVE
    from local_platform.migration.evaluation_inputs import publish_replica

    binding = {"ref": "asset@1", "sha256": "b" * 64}
    if area == "source":
        binding.update(layout="robocasa-native/pretrain-v4", expanded_bytes=110, file_count=1)
    name = ARCHIVE if area == "source" else "weights"
    row = dict(path=name, sha256="f" * 64, size_bytes=20, object_key="key", version_id="first")
    profile = SimpleNamespace(**{area + "_artifact": binding})
    config = SimpleNamespace(profiles={"policy": profile}, runtime_root="/app")
    store = SimpleNamespace(objects=object(), resolve=lambda project, ref, **kw: dict(sha256=binding["sha256"], files=[row]))
    # Enough space for the ZIP alone must not let extraction begin.
    free = 129 if area == "source" else 19
    monkeypatch.setattr("os.statvfs", lambda root: SimpleNamespace(f_bavail=free, f_frsize=1))
    with pytest.raises(ValueError, match="Insufficient space"):
        publish_replica(store, config, "policy", area, tmp_path)
    assert not list(tmp_path.iterdir())
