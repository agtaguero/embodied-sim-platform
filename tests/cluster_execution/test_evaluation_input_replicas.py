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
