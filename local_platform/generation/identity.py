"""Worker identity covers its execution core; providers bind their own sources.

Display, exports and unrelated providers do not invalidate a frozen worker.
The selected provider is checked independently immediately before import.
"""
import hashlib
import json
import os
from pathlib import Path
from ..native.source_identity import with_execution_dependencies


def verified_release(spec):
    """The authenticated Pod sets this only after checking the seal and pinning the read-only inputs."""
    target = os.environ.get("SIM_PLATFORM_VERIFIED_GENERATION_RELEASE")
    if target is None:
        return False
    from local_platform.cluster_execution.artifacts import digest
    binding = spec.get("cluster", {})
    release = binding.get("generation_release", {})
    if (not os.statvfs("/").f_flag & os.ST_RDONLY
            or target != release.get("target") or release.get("recipe_id") != spec["recipe"]["id"]
            or os.environ.get("SIM_PLATFORM_EXECUTION_IMAGE") != binding.get("image_digest")
            or os.environ.get("SIM_PLATFORM_EXECUTION_PROFILE_SHA256") != binding.get("profile_sha256")
            or digest(spec["execution"]) != release.get("execution_sha256")):
        raise ValueError("Frozen generation execution differs from its qualified release")
    return True

WORKER_SOURCES = (
    "local_platform/__init__.py",
    "local_platform/runtime_paths.py",
    "local_platform/generation/__init__.py",
    "local_platform/generation/identity.py",
    "local_platform/generation/worker.py",
    "local_platform/generation/provider_registry.py",
    "local_platform/data_assets/__init__.py",
    "local_platform/data_assets/dataset.py",
    "local_platform/data_assets/export_summary.py",
    "local_platform/data_assets/lerobot_schema.py",
    "local_platform/native/__init__.py",
    "local_platform/native/source_identity.py",
    "local_platform/native/supervised_process.py",
)


def worker_code_sources(root):
    return with_execution_dependencies(root, WORKER_SOURCES)


def worker_code_identity(root):
    root = Path(root).resolve()
    content = {}
    for name in worker_code_sources(root):
        path = root / name
        if any(part.is_symlink() for part in (path, *path.parents)) or not path.is_file():
            raise ValueError("Worker source must be an ordinary repository file: " + name)
        content[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
