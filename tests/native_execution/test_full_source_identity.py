"""Execution fingerprints follow repository code, without running it to discover imports."""
import hashlib
from pathlib import Path
import shutil

import pytest

from local_platform.native.source_identity import with_execution_dependencies
from local_platform.generation import capture_identity
from local_platform.generation.identity import WORKER_SOURCES, worker_code_identity

ROOT = Path(__file__).resolve().parents[2]


def write(root, name, body=''):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def test_full_closure_follows_non_native_helpers_cycles_and_package_initializers(tmp_path):
    names = ['local_platform/__init__.py', 'local_platform/native/__init__.py',
             'local_platform/native/source_identity.py', 'local_platform/tasks/__init__.py',
             'local_platform/tasks/worker.py', 'local_platform/helpers/__init__.py',
             'local_platform/helpers/core.py', 'local_platform/helpers/format.py',
             'local_platform/constant.py', 'config/frozen.json']
    for name in names:
        write(tmp_path, name)
    write(tmp_path, 'local_platform/tasks/__init__.py', 'from local_platform import constant\n')
    write(tmp_path, 'local_platform/tasks/worker.py',
          'raise RuntimeError("Must never execute during source discovery")\n'
          'def execute():\n    from local_platform.helpers import core\n')
    write(tmp_path, 'local_platform/helpers/core.py', 'from .format import encode\n')
    write(tmp_path, 'local_platform/helpers/format.py',
          'from local_platform.tasks import worker\ndef encode(): pass\n')
    write(tmp_path, 'local_platform/unrelated.py')
    actual = with_execution_dependencies(tmp_path, ['local_platform/tasks/worker.py', 'config/frozen.json'])
    assert actual == sorted(names)


@pytest.mark.parametrize('loader', [
    'import importlib\nimportlib.import_module("local_platform.helpers.core")',
    'import importlib as loader\nloader.import_module("local_platform.helpers.core")',
    'from importlib import import_module as load\nload("local_platform.helpers.core")',
    '__import__("local_platform.helpers.core")',
])
def test_literal_dynamic_imports_bind_their_dependency(tmp_path, loader):
    for name in ('local_platform/native/source_identity.py', 'local_platform/helpers/__init__.py',
                 'local_platform/helpers/core.py'):
        write(tmp_path, name)
    write(tmp_path, 'local_platform/worker.py', loader)
    assert 'local_platform/helpers/core.py' in with_execution_dependencies(tmp_path, ['local_platform/worker.py'])


@pytest.mark.parametrize('source', ['../outside.py', '/outside.py', 'local_platform/missing.py'])
def test_invalid_or_missing_sources_are_rejected(tmp_path, source):
    write(tmp_path, 'local_platform/native/source_identity.py')
    with pytest.raises(ValueError, match='ordinary file'):
        with_execution_dependencies(tmp_path, [source])


def test_symlink_dependency_is_rejected(tmp_path):
    write(tmp_path, 'local_platform/native/source_identity.py')
    write(tmp_path, 'local_platform/worker.py', 'import local_platform.helper\n')
    target = write(tmp_path, 'outside.py')
    (tmp_path / 'local_platform/helper.py').symlink_to(target)
    with pytest.raises(ValueError, match='ordinary file'):
        with_execution_dependencies(tmp_path, ['local_platform/worker.py'])


def test_worker_discovers_new_transitive_dependencies_without_a_handwritten_list(tmp_path):
    for name in WORKER_SOURCES:
        write(tmp_path, name)
    worker = tmp_path / 'local_platform/generation/worker.py'
    worker.write_text('from local_platform.data_assets import new_helper\n')
    helper = write(tmp_path, 'local_platform/data_assets/new_helper.py', 'VALUE = 1\n')
    before = worker_code_identity(tmp_path)
    helper.write_text('VALUE = 2\n')
    assert worker_code_identity(tmp_path) != before


@pytest.mark.parametrize('backend', sorted(capture_identity.BACKENDS))
def test_capture_closes_only_the_selected_backend_and_excludes_control_plane(backend):
    listed = capture_identity.code_sources(backend)
    selected = capture_identity.BACKENDS[backend][0]
    for name, _ in capture_identity.BACKENDS.values():
        assert (f'local_platform/generation/{name}.py' in listed) == (name == selected)
    assert not set(listed) & {
        'local_platform/generation/capture.py', 'local_platform/generation/capture_catalog.py',
        'local_platform/generation/catalog.py', 'local_platform/models/control.py',
    }
    assert listed == with_execution_dependencies(ROOT, listed)


def test_capture_backend_mutation_does_not_invalidate_others(tmp_path):
    sources = set().union(*(capture_identity.code_sources(name) for name in capture_identity.BACKENDS))
    for name in sources:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    before = {name: capture_identity.code_identity(name, root=tmp_path) for name in capture_identity.BACKENDS}
    path = tmp_path / 'local_platform/generation/capture_maniskill.py'
    path.write_text(path.read_text() + '\n# changed capture implementation\n')
    after = {name: capture_identity.code_identity(name, root=tmp_path) for name in capture_identity.BACKENDS}
    assert {name for name in before if before[name] != after[name]} == {'maniskill'}


def test_capture_entry_load_is_restricted_to_fixed_backend(monkeypatch):
    calls = []
    monkeypatch.setattr(capture_identity.importlib, 'import_module', calls.append)
    with pytest.raises(ValueError, match='Unregistered capture backend'):
        capture_identity.load_backend('outside/arbitrary')
    assert calls == []


def test_shared_dependency_change_is_visible_to_every_reached_inventory(tmp_path):
    for name in ('local_platform/native/source_identity.py', 'local_platform/helper.py'):
        write(tmp_path, name)
    for name in ('a', 'b'):
        write(tmp_path, f'local_platform/{name}.py', 'from local_platform import helper\n')
    inventories = [with_execution_dependencies(tmp_path, [f'local_platform/{name}.py']) for name in ('a', 'b')]
    def fingerprint(names):
        return {name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() for name in names}
    before = [fingerprint(names) for names in inventories]
    (tmp_path / 'local_platform/helper.py').write_text('changed = True\n')
    assert all(fingerprint(names) != original for names, original in zip(inventories, before))
