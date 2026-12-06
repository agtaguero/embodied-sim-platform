import hashlib
import io
import os
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import (INPUT_SCHEMA, digest, file_identity,
    localize_inputs, prepare_output, resolve_references, seal_outputs)
from local_platform.cluster_execution.artifact_store import worker_io


def manifest(root, names):
    rows = [{"path": name, **file_identity(root / name)} for name in names]
    return {"schema": INPUT_SCHEMA, "files": rows, "sha256": digest(rows)}


def readonly(monkeypatch):
    real = os.statvfs
    def statvfs(path):
        value = real(path)
        return SimpleNamespace(f_flag=value.f_flag | os.ST_RDONLY, f_bavail=value.f_bavail, f_frsize=value.f_frsize)
    monkeypatch.setattr(os, "statvfs", statvfs)


def test_paced_input_preserves_the_frozen_object_and_startup_deadline(tmp_path, monkeypatch):
    data = b"x" * worker_io.MIB * 2
    row = {"url": "https://objects.invalid/input", "version_id": "fixed", "size_bytes": len(data),
           "sha256": hashlib.sha256(data).hexdigest()}

    class Response(io.BytesIO):
        headers = {"x-amz-version-id": "fixed", "Content-Length": str(len(data))}

    elapsed = []
    monkeypatch.setattr(worker_io, "transfer_request", lambda *a, **kw: Response(data))
    monkeypatch.setattr(worker_io, "time", SimpleNamespace(monotonic=lambda: sum(elapsed), sleep=elapsed.append))
    monkeypatch.setenv("SIM_PLATFORM_STAGE_MIB_PER_SECOND", "64")
    target = tmp_path / "input"
    worker_io.receive_file(row, target, deadline=1)
    # Pace between blocks. A completed transfer need not sleep after the last byte.
    assert target.read_bytes() == data and sum(elapsed) == 1 / 64
    with pytest.raises(ValueError, match="startup budget"):
        worker_io.receive_file(row, target, deadline=sum(elapsed) + 0.01)
    monkeypatch.setenv("SIM_PLATFORM_STAGE_MIB_PER_SECOND", "0")
    with pytest.raises(ValueError, match="positive"):
        worker_io.receive_file(row, target, deadline=1)


def test_published_model_verifies_frozen_grants_without_download(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    weights = model / "weights"
    weights.write_bytes(b"weights")
    row = {"path": "weights", **file_identity(weights)}
    binding = {"ref": "frozen", "sha256": "a" * 64, "size_bytes": 7, "content_sha256": digest([row])}
    def grant(operation, *, offset, area):
        assert (operation, offset, area) == ("stage-inputs", 0, "model")
        return {"ref": binding["ref"], "manifest_sha256": binding["sha256"], "file_count": 1,
                "files": [{**row, "version_id": "exact"}], "next_offset": None}
    def check():
        return worker_io._stage_area(SimpleNamespace(call=grant), tmp_path, "model", binding["ref"], binding["sha256"],
                                     {"model_inputs": binding}, 100, worker_io.time.monotonic() + 10)
    monkeypatch.setenv("SIM_PLATFORM_VERIFY_MOUNTED_MODEL", "1")
    monkeypatch.setattr(worker_io, "receive_file", lambda *args, **kwargs: pytest.fail("read-only model was downloaded"))
    with pytest.raises(ValueError, match="read-only"):
        check()
    readonly(monkeypatch)
    assert check() == 7
    weights.write_bytes(b"changed")
    with pytest.raises(ValueError, match="frozen file inventory"):
        check()
    binding["content_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="administrator inventory"):
        check()


def test_content_identity_survives_inode_and_mount_changes(tmp_path, monkeypatch):
    first, second = tmp_path / "node-a", tmp_path / "node-b"
    first.mkdir(); second.mkdir()
    for root in (first, second):
        (root / "weights.bin").write_bytes(b"same pinned weights")
    assert (first / "weights.bin").stat().st_ino != (second / "weights.bin").stat().st_ino
    fixed = manifest(first, ["weights.bin"])
    readonly(monkeypatch)
    a, b = localize_inputs(fixed, first), localize_inputs(fixed, second)
    assert a.manifest == b.manifest
    assert a.provenance["input_manifest_sha256"] == b.provenance["input_manifest_sha256"]
    (second / "weights.bin").write_bytes(b"changed")
    with pytest.raises(ValueError, match="content differs"):
        localize_inputs(fixed, second)


def test_inputs_must_be_readonly_complete_and_link_free(tmp_path, monkeypatch):
    (tmp_path / "bound").write_bytes(b"x")
    fixed = manifest(tmp_path, ["bound"])
    with pytest.raises(ValueError, match="read-only"):
        localize_inputs(fixed, tmp_path)
    readonly(monkeypatch)
    (tmp_path / "unbound").write_bytes(b"unbound")
    with pytest.raises(ValueError, match="undeclared"):
        localize_inputs(fixed, tmp_path)
    (tmp_path / "unbound").unlink()
    (tmp_path / "alias").symlink_to(tmp_path / "bound")
    with pytest.raises(ValueError, match="ordinary"):
        localize_inputs(fixed, tmp_path)


def test_explicit_localization_rejects_legacy_paths_and_escape(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"; inputs.mkdir()
    (inputs / "bound").write_bytes(b"x")
    readonly(monkeypatch)
    localized = localize_inputs(manifest(inputs, ["bound"]), inputs)
    output = prepare_output(tmp_path / "outputs", "native", "run", "attempt", "pod-a")
    assert resolve_references({"path": {"$input": "bound"}}, localized, output, tmp_path) == {"path": str(inputs / "bound")}
    for value in ({"path": "/old-node/model"}, {"path": {"$output": "../escape"}}, {"path": {"$input": "missing"}}):
        with pytest.raises(ValueError):
            resolve_references(value, localized, output, tmp_path)
    with pytest.raises(FileExistsError):
        prepare_output(tmp_path / "outputs", "native", "run", "attempt", "pod-a")
    assert prepare_output(tmp_path / "outputs", "native", "run", "attempt", "pod-b") != output


def test_output_manifest_is_private_content_and_fenced_identity(tmp_path):
    output = prepare_output(tmp_path, "scope", "run", "attempt", "pod")
    (output / "result.json").write_bytes(b"{}")
    identity = {"attempt_id": "attempt", "pod_uid": "pod", "fencing_token": 7}
    result = seal_outputs(output, identity, max_bytes=100)
    assert result["fencing_token"] == 7
    assert result["files"] == [{"path": "result.json", "size_bytes": 2, "sha256": hashlib.sha256(b"{}").hexdigest()}]
    with pytest.raises(ValueError, match="budget"):
        seal_outputs(output, identity, max_bytes=1)
