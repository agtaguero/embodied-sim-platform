"""Worker identity covers its execution core; providers bind their own sources.

Display, exports and unrelated providers do not invalidate a frozen worker.
The selected provider is checked independently immediately before import.
"""
import hashlib
import json
from pathlib import Path
from ..native.source_identity import with_execution_dependencies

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
