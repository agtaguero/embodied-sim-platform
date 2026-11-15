"""Closed source identities for fixed repository-owned subprocess workers."""
import hashlib
import json
from pathlib import Path

from .source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]


def worker_sources(module, root=ROOT):
    """The caller supplies a fixed entry module, never a request-selected module."""
    parts = module.split('.')
    if parts[0] != 'local_platform' or parts[-1] != 'worker' or not all(part.isidentifier() for part in parts):
        raise ValueError('Worker identity requires a repository worker entry module')
    return with_execution_dependencies(root, [module.replace('.', '/') + '.py'])


def worker_code_identity(module, root=ROOT):
    root = Path(root)
    sources = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
               for name in worker_sources(module, root)}
    return hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def verify_worker_request(request, module, root=ROOT):
    if request.get('implementation_sha256') != worker_code_identity(module, root):
        raise ValueError('Worker implementation differs from the frozen request')
