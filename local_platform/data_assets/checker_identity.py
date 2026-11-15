"""Small format-check execution identity, independent of native providers/models."""
from __future__ import annotations
import hashlib
from importlib.metadata import version
from pathlib import Path
import platform

ROOT = Path(__file__).resolve().parents[1]
CHECKER_SOURCES = ('data_assets/acquisition_io.py', 'data_assets/acquisition_worker.py',
                   'data_assets/checker_identity.py', 'data_assets/registry.py',
                   'data_assets/source_integrity.py', 'data_assets/dataset.py')


def checker_identity(*, runtime=False):
    """The control plane reads package metadata; only the worker imports array libraries."""
    versions = {name: version(name) for name in ('h5py', 'numpy')}
    if runtime:
        import h5py
        import numpy
        versions = {'h5py': h5py.__version__, 'numpy': numpy.__version__}
    return {'schema_version':'official-format-checker.v1', 'python':platform.python_version(),
            'libraries':versions,
            'source_sha256':{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in CHECKER_SOURCES}}
