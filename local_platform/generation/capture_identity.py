"""Selected capture execution sources, independent of catalog display and HTTP control."""
import hashlib
import importlib
from pathlib import Path

from local_platform.native.content import digest
from local_platform.native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]
BACKENDS = {
    'portable': ('capture_portable', 'CaptureSession'),
    'maniskill': ('capture_maniskill', 'ManiSkillCapture'),
    'robotwin': ('capture_robotwin', 'RoboTwinCapture'),
}


def _backend(backend):
    if backend not in BACKENDS:
        raise ValueError('Unregistered capture backend')
    return BACKENDS[backend]


def code_sources(backend='portable', *, root=None):
    root = Path(root or ROOT).resolve()
    module, _ = _backend(backend)
    names = ['local_platform/generation/capture_worker.py',
             'local_platform/generation/capture_identity.py',
             'local_platform/native/supervised_process.py',
             f'local_platform/generation/{module}.py']
    if backend != 'portable':
        names.append(f'config/runtime-specs/{backend}/tasks.json')
    return with_execution_dependencies(root, names)


def code_identity(backend='portable', *, root=None):
    root = Path(root or ROOT).resolve()
    return digest({name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                   for name in code_sources(backend, root=root)})


def load_backend(backend):
    """Load only the fixed entry whose complete identity was checked by the worker."""
    name, entry = _backend(backend)
    module = importlib.import_module('local_platform.generation.' + name)
    if Path(module.__file__).resolve() != ROOT / f'local_platform/generation/{name}.py':
        raise ValueError('Capture backend imported a different source checkout')
    return getattr(module, entry)
