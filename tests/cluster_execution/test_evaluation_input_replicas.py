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
