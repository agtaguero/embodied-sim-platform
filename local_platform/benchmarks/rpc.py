"""Frozen RPC dependencies for a shared RoboCasa runtime, without altering it."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
from local_platform.runtime_paths import runtime_overlay

ROOT = Path(__file__).resolve().parents[2]
OVERLAY_PATH = runtime_overlay(ROOT, "benchmark-rpc") / "cp311"
VERSIONS = {"grpcio": "1.62.3", "protobuf": "4.25.8"}
SCHEMA = "benchmark-policy-rpc-overlay.v1"


def _snapshot(path):
    path = Path(path)
    if path != OVERLAY_PATH or path.resolve() != OVERLAY_PATH.absolute() or not path.is_dir():
        raise ValueError("RoboCasa RPC overlay is absent or outside its fixed project path; run scripts/setup/setup_benchmark_rpc.sh")
    for required in ("grpc/__init__.py", "google/protobuf/__init__.py", "google/protobuf/internal/builder.py"):
        if not (path / required).is_file():
            raise ValueError("RoboCasa RPC overlay is incomplete; run scripts/setup/setup_benchmark_rpc.sh")
    versions = {dist.metadata["Name"].lower(): dist.version for dist in importlib.metadata.distributions(path=[str(path)])}
    if versions != VERSIONS:
        raise ValueError("RoboCasa RPC overlay package versions differ from the fixed transport versions")
    digest, count, size = hashlib.sha256(), 0, 0
    for file in sorted(path.rglob("*")):
        relative = file.relative_to(path)
        if file.is_symlink():
            raise ValueError("RPC overlay may not contain symbolic links")
        if not file.is_file() or "__pycache__" in relative.parts or file.suffix in {".pyc", ".pyo"}:
            continue
        content = file.read_bytes()
        record = json.dumps([relative.as_posix(), len(content), hashlib.sha256(content).hexdigest()], separators=(",", ":"))
        digest.update((record + "\n").encode())
        count += 1
        size += len(content)
    return {"schema_version": SCHEMA, "path": str(path), "python_abi": "cp311", "versions": versions,
            "sha256": digest.hexdigest(), "file_count": count, "size_bytes": size}


def freeze_rpc_overlay(benchmark_id, python_version):
    if benchmark_id != "robocasa":
        return None
    if str(python_version).split(".")[:2] != ["3", "11"]:
        raise ValueError("RoboCasa policy RPC overlay requires the configured Python 3.11 runtime")
    return _snapshot(OVERLAY_PATH)


def verify_rpc_overlay(binding):
    if binding is None:
        return None
    if not isinstance(binding, dict) or binding.get("schema_version") != SCHEMA:
        raise ValueError("Unknown benchmark RPC overlay binding")
    if binding.get("path") != str(OVERLAY_PATH):
        raise ValueError("RPC overlay path differs from the fixed project allowlist")
    if _snapshot(OVERLAY_PATH) != binding:
        raise ValueError("RoboCasa RPC overlay contents differ from the frozen execution binding")
    return binding


def configure_rpc_overlay(binding, env):
    """Validate then modify only a child process's environment dictionary."""
    verify_rpc_overlay(binding)
    if binding is not None:
        previous = env.get("PYTHONPATH", "")
        paths = [part for part in previous.split(os.pathsep) if part and part != binding["path"]]
        env["PYTHONPATH"] = os.pathsep.join([binding["path"], *paths])
    return env
