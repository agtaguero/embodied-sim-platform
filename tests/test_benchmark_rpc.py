"""Shared-runtime RPC overlay integrity without importing simulator packages."""
import copy
from pathlib import Path

import pytest

from local_platform import benchmark_rpc as rpc


@pytest.fixture
def overlay(tmp_path, monkeypatch):
    path = tmp_path / "cp311"
    monkeypatch.setattr(rpc, "OVERLAY_PATH", path)
    for filename in ("grpc/__init__.py", "google/protobuf/__init__.py", "google/protobuf/internal/builder.py"):
        file = path / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("# transport fixture\n")
    for name, version in rpc.VERSIONS.items():
        info = path / f"{name}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    return path


def test_overlay_frozen_content_and_worker_environment_are_reproducible(overlay):
    binding = rpc.freeze_rpc_overlay("robocasa", "3.11.15")
    assert binding["versions"] == rpc.VERSIONS and binding["file_count"] == 5
    assert rpc.verify_rpc_overlay(binding) == binding
    env = {"PYTHONPATH": "/existing/project", "UNCHANGED": "yes"}
    assert rpc.configure_rpc_overlay(binding, env) is env
    assert env["PYTHONPATH"] == str(overlay) + ":/existing/project"
    rpc.configure_rpc_overlay(binding, env)
    assert env["PYTHONPATH"].count(str(overlay)) == 1
    assert env["UNCHANGED"] == "yes"
    cache = overlay / "grpc/__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-311.pyc").write_bytes(b"runtime generated")
    assert rpc.verify_rpc_overlay(binding) == binding


def test_overlay_rejects_modified_content_and_path_escape(overlay):
    binding = rpc.freeze_rpc_overlay("robocasa", "3.11")
    changed = copy.deepcopy(binding)
    changed["path"] = str(overlay.parent)
    with pytest.raises(ValueError, match="allowlist"):
        rpc.verify_rpc_overlay(changed)
    (overlay / "grpc/__init__.py").write_text("# changed transport\n")
    with pytest.raises(ValueError, match="contents differ"):
        rpc.verify_rpc_overlay(binding)


def test_overlay_is_only_used_for_known_python_abi_and_benchmark(overlay):
    assert rpc.freeze_rpc_overlay("maniskill", "3.12") is None
    with pytest.raises(ValueError, match="Python 3.11"):
        rpc.freeze_rpc_overlay("robocasa", "3.12")
    (overlay / "google/protobuf/internal/builder.py").unlink()
    with pytest.raises(ValueError, match="incomplete"):
        rpc.freeze_rpc_overlay("robocasa", "3.11")


def test_overlay_rejects_version_drift_and_symlinks(overlay):
    (overlay / "grpcio-1.62.3.dist-info/METADATA").write_text("Name: grpcio\nVersion: 1.84.0\n")
    with pytest.raises(ValueError, match="versions differ"):
        rpc.freeze_rpc_overlay("robocasa", "3.11")
    (overlay / "grpcio-1.62.3.dist-info/METADATA").write_text("Name: grpcio\nVersion: 1.62.3\n")
    (overlay / "grpc/external.py").symlink_to(overlay / "grpc/__init__.py")
    with pytest.raises(ValueError, match="symbolic links"):
        rpc.freeze_rpc_overlay("robocasa", "3.11")
