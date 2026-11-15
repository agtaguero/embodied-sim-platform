"""Execution inventories bind the shared native code they reach.

An inventory lists the repository files whose bytes form an execution identity.
Every ``local_platform.native`` helper a listed file imports must be listed, and
the native layer is closed over everything it imports, including executed package
``__init__`` files. Imports are read with a parser independent of
``native/source_identity.py``; nothing here imports or runs execution code.
"""
import ast
from functools import lru_cache
import json
from pathlib import Path

import pytest

from local_platform.native.source_identity import with_native_dependencies

ROOT = Path(__file__).resolve().parents[2]
NATIVE = 'local_platform.native'
PROVIDERS = sorted(path.stem for path in (ROOT / 'local_platform/generation/providers').glob('*.json'))


@lru_cache(maxsize=None)
def _imports(name, root=ROOT):
    """Dotted local_platform names imported anywhere in one source file."""
    module = name.removesuffix('.py').replace('/', '.')
    package = module.removesuffix('.__init__') if name.endswith('/__init__.py') else module.rpartition('.')[0]
    found = set()
    for node in ast.walk(ast.parse((root / name).read_bytes())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split('.')[:len(package.split('.')) - node.level + 1] if node.level else []
            base = '.'.join([*parts, *([node.module] if node.module else [])])
            found.add(base)
            found.update(base + '.' + alias.name for alias in node.names)
    return frozenset(item for item in found if item.split('.')[0] == 'local_platform')


def _executed(dotted, root=ROOT):
    """Files run by importing a dotted name: each package level, then the module."""
    parts, files = dotted.split('.'), []
    for end in range(1, len(parts) + 1):
        stem = '/'.join(parts[:end])
        if (root / stem / '__init__.py').is_file():
            files.append(stem + '/__init__.py')
        elif (root / (stem + '.py')).is_file():
            files.append(stem + '.py')
    return files


def _native(dotted):
    return dotted == NATIVE or dotted.startswith(NATIVE + '.')


def required(listed, root=ROOT):
    """Native code reached from an inventory, closed over all of its own imports."""
    python = [name for name in listed if name.endswith('.py')]
    pending = [name for name in python if name.startswith('local_platform/native/')]
    for name in python:
        pending += [file for dotted in _imports(name, root) if _native(dotted) for file in _executed(dotted, root)]
    core = set()
    while pending:
        name = pending.pop()
        if name not in core:
            core.add(name)
            pending += [file for dotted in _imports(name, root) for file in _executed(dotted, root)]
    return core


def _closure(listed):
    pending, seen = [name for name in listed if name.endswith('.py')], set()
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            pending += [file for dotted in _imports(name) for file in _executed(dotted)]
    return seen


def _benchmark_inventories():
    from local_platform.libero_execution import preflight as libero
    from local_platform.maniskill_execution import preflight as maniskill
    from local_platform.robocasa_execution import model_registry as robocasa_model
    from local_platform.robocasa_serial import service as robocasa_serial
    from local_platform.robodojo import preflight as robodojo
    from local_platform.robotwin_execution import model_registry as robotwin_model, native as robotwin_native
    from local_platform.robotwin_serial import service as robotwin_serial
    from local_platform.simpler_execution import preflight as simpler
    from local_platform.vla import control as vla
    from local_platform.vla.catalog import MODELS
    inventories = {
        'robotwin-model': robotwin_model.platform_sources, 'robotwin-native': robotwin_native.platform_sources,
        'robocasa-model': robocasa_model.platform_sources, 'robotwin-serial': robotwin_serial.implementation_sources,
        'robocasa-serial': robocasa_serial.implementation_sources, 'libero': libero.implementation_sources,
        'maniskill': maniskill.implementation_sources, 'simpler': simpler.implementation_sources,
        'robodojo': robodojo.implementation_sources}
    inventories.update({'vla-' + key: (lambda key=key: vla.implementation_sources(key)) for key in MODELS})
    return inventories


BENCHMARK_INVENTORIES = sorted(_benchmark_inventories())


@pytest.mark.parametrize('inventory', BENCHMARK_INVENTORIES)
def test_benchmark_inventory_binds_reached_native_code(inventory):
    listed = _benchmark_inventories()[inventory]()
    assert listed == sorted(set(listed))
    assert sorted(required(listed) - set(listed)) == []


@pytest.mark.parametrize('inventory', ['robotwin-model', 'robotwin-native', 'robocasa-model'])
def test_model_inventories_bind_the_shared_policy_transport(inventory):
    # RoboTwin policy.py and RoboCasa process.py delegate transport, timeouts and RNG checks here.
    assert 'local_platform/native/policy_process.py' in _benchmark_inventories()[inventory]()


@pytest.mark.parametrize('provider', PROVIDERS)
def test_generation_provider_binds_reached_native_code(provider):
    from local_platform.generation.provider_registry import code_sources
    listed = code_sources(provider)
    assert sorted(required(listed) - set(listed)) == []


@pytest.mark.parametrize('backend', ['portable', 'maniskill', 'robotwin'])
def test_capture_backend_binds_reached_native_code(backend):
    from local_platform.generation.capture_catalog import code_sources
    listed = code_sources(backend)
    assert sorted(required(listed) - set(listed)) == []


def test_generation_worker_identity_covers_its_whole_import_closure():
    # Providers are imported dynamically after their own identity check.
    from local_platform.generation.identity import WORKER_SOURCES
    assert sorted(_closure(WORKER_SOURCES) - set(WORKER_SOURCES)) == []


def _write(root, name, text=''):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_native_dependencies_follow_the_core_but_not_listed_callers(tmp_path):
    for name in ('local_platform/__init__.py', 'local_platform/native/__init__.py', 'local_platform/shared/__init__.py',
                 'local_platform/native/source_identity.py', 'local_platform/shared/media.py', 'local_platform/unused.py'):
        _write(tmp_path, name)
    _write(tmp_path, 'local_platform/caller.py', 'from local_platform.native import helper\nimport local_platform.other\n')
    _write(tmp_path, 'local_platform/other.py', 'from local_platform import unused\n')
    _write(tmp_path, 'local_platform/native/helper.py', 'def f():\n    from ..shared.media import recorder\n')
    _write(tmp_path, 'config/inputs.json', json.dumps({}))
    listed = ['local_platform/caller.py', 'config/inputs.json']
    actual = with_native_dependencies(tmp_path, listed)
    assert actual == sorted({
        'config/inputs.json', 'local_platform/__init__.py', 'local_platform/caller.py',
        'local_platform/native/__init__.py', 'local_platform/native/helper.py',
        'local_platform/native/source_identity.py', 'local_platform/shared/__init__.py', 'local_platform/shared/media.py'})
    # The independent reader agrees; a caller's non-native imports stay explicit.
    assert required(actual, tmp_path) <= set(actual)
    assert 'local_platform/other.py' not in actual


def test_native_dependencies_reject_missing_sources(tmp_path):
    _write(tmp_path, 'local_platform/native/source_identity.py')
    with pytest.raises(ValueError, match='ordinary file'):
        with_native_dependencies(tmp_path, ['local_platform/missing.py'])
