"""Every execution inventory closes all repository imports from its selected entries.

This parser is independent of the production identity builder. Runtime-selected
entry modules are seeded by the corresponding registry or fixed worker mapping.
"""
import ast
from functools import lru_cache
import json
from pathlib import Path

import pytest

from local_platform.native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]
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


def required(listed, root=ROOT):
    pending = [name for name in listed if name.endswith('.py')]
    seen = set()
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            dotted = name.removesuffix('.py').replace('/', '.')
            pending += _executed(dotted, root)
            pending += [file for dependency in _imports(name, root) for file in _executed(dependency, root)]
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
    from local_platform.vla import source_identity as vla
    from local_platform.vla.catalog import MODELS
    inventories = {
        'robotwin-model': robotwin_model.platform_sources, 'robotwin-native': robotwin_native.platform_sources,
        'robocasa-model': robocasa_model.platform_sources, 'robotwin-serial': robotwin_serial.implementation_sources,
        'robocasa-serial': robocasa_serial.implementation_sources,
        'maniskill': maniskill.implementation_sources, 'simpler': simpler.implementation_sources,
        'robodojo': robodojo.implementation_sources}
    inventories.update({'vla-' + key: (lambda key=key: vla.implementation_sources(key)) for key in MODELS})
    inventories.update({'libero-' + key: (lambda key=key: libero.implementation_sources(key)) for key in MODELS})
    return inventories


BENCHMARK_INVENTORIES = sorted(_benchmark_inventories())


@pytest.mark.parametrize('inventory', BENCHMARK_INVENTORIES)
def test_benchmark_inventory_binds_its_complete_import_closure(inventory):
    listed = _benchmark_inventories()[inventory]()
    assert listed == sorted(set(listed))
    assert sorted(required(listed) - set(listed)) == []


@pytest.mark.parametrize('inventory', ['robotwin-model', 'robotwin-native', 'robotwin-serial', 'robocasa-serial'])
def test_streaming_policy_inventories_bind_the_shared_transport(inventory):
    # Streaming clients own timeouts and process reaping through this transport.
    assert 'local_platform/native/policy_process.py' in _benchmark_inventories()[inventory]()


def test_robocasa_one_shot_qualification_binds_protocol_without_streaming_client():
    # Qualification invokes `policy forward` through OwnedProcesses; streaming
    # JsonPolicyProcess is used by the serial evaluator, not the one-shot probe.
    listed = _benchmark_inventories()['robocasa-model']()
    assert 'local_platform/native/policy_protocol.py' in listed
    assert 'local_platform/native/processes.py' in listed
    assert 'local_platform/native/policy_process.py' not in listed


def test_shared_episode_media_has_no_run_control_or_http_dependencies():
    listed = with_execution_dependencies(ROOT, ['local_platform/native/episode_media.py'])
    assert 'local_platform/native/media.py' in listed
    assert not any(name.startswith(('local_platform/runs/', 'local_platform/app/')) for name in listed)
    assert not any(name.endswith('/api.py') for name in listed)


@pytest.mark.parametrize('inventory', BENCHMARK_INVENTORIES)
def test_benchmark_recording_binds_shared_media_without_execution_http(inventory):
    listed = _benchmark_inventories()[inventory]()
    if 'local_platform/native/episode_media.py' in listed:
        assert 'local_platform/native/media.py' in listed
    assert 'local_platform/protocol_plans/execution_api.py' not in listed
    assert 'local_platform/runs/media.py' not in listed


@pytest.mark.parametrize('provider', PROVIDERS)
def test_generation_provider_binds_its_complete_import_closure(provider):
    from local_platform.generation.provider_registry import code_sources
    listed = code_sources(provider)
    assert sorted(required(listed) - set(listed)) == []


@pytest.mark.parametrize('backend', ['portable', 'maniskill', 'robotwin'])
def test_capture_backend_binds_its_complete_import_closure(backend):
    from local_platform.generation.capture_catalog import code_sources
    listed = code_sources(backend)
    assert sorted(required(listed) - set(listed)) == []


@pytest.mark.parametrize('module', [
    'asset_inspection', 'scene_composition', 'composed_tasks', 'resource_execution', 'resource_evaluation',
])
def test_resource_worker_inventory_covers_its_full_import_closure(module):
    from local_platform.native.worker_identity import worker_sources
    listed = worker_sources('local_platform.' + module + '.worker')
    assert sorted(required(listed) - set(listed)) == []
    assert not any(name.endswith(('/api.py', '/service.py')) for name in listed)


def test_run_worker_identity_binds_its_dispatch_candidates_and_policy_client():
    from local_platform.runners import NATIVE_RUNNERS
    from local_platform.model_evaluation.runner import ADAPTER_CLASSES
    from local_platform.runs.bindings import integration_runner_sources
    listed = integration_runner_sources()
    assert sorted(required(listed) - set(listed)) == []
    assert {f'local_platform/runners/{name}.py' for name in NATIVE_RUNNERS} <= set(listed)
    assert {f'local_platform/benchmarks/{name}.py' for name in ADAPTER_CLASSES} <= set(listed)
    # The worker reaches the policy through this client; editing it must refreeze runs.
    assert 'local_platform/models/policy_client.py' in listed
    assert not any(name.endswith(('/api.py', '/service.py', '/manager.py')) for name in listed)


def test_external_consumer_identity_binds_its_entries_without_control_plane_storage():
    from local_platform.model_entry.control import CONSUMER_ENTRIES, consumer_sources
    listed = consumer_sources()
    assert sorted(required(listed) - set(listed)) == []
    assert set(CONSUMER_ENTRIES) <= set(listed)
    assert 'local_platform/external_policy/supervisor.py' in listed
    assert 'local_platform/vla/policy.py' in listed
    assert not any(name.startswith('local_platform/model_registry/') or name.endswith('/api.py') for name in listed)


def test_external_supervisor_change_invalidates_consumer_identity(monkeypatch):
    from local_platform.model_entry.control import consumer_identity
    before = consumer_identity()
    original = Path.read_bytes
    supervisor = ROOT / 'local_platform/external_policy/supervisor.py'
    monkeypatch.setattr(Path, 'read_bytes',
        lambda path: original(path) + (b'\n# changed supervisor\n' if path == supervisor else b''))
    assert consumer_identity() != before


# Repository modules imported under a computed name are invisible to the closure;
# each site's candidates are seeded by the inventory named here.
COMPUTED_REPOSITORY_IMPORTS = {
    ('local_platform/worker.py', 'local_platform.runners.'): 'runs.bindings seeds runners.NATIVE_RUNNERS',
    ('local_platform/model_evaluation/runner.py', 'local_platform.benchmarks.'): 'runs.bindings seeds ADAPTER_CLASSES',
    ('local_platform/generation/provider_registry.py', 'local_platform.generation.'): 'provider registration module',
    ('local_platform/generation/capture_identity.py', 'local_platform.generation.'): 'capture backend dependencies',
    # Catalog reads run in the control plane; their results enter the recipe
    # fingerprint and the registration bytes enter the provider identity.
    ('local_platform/generation/catalog_reads.py', 'local_platform.'): 'provider registration catalog reads',
    ('local_platform/models/serial_catalog.py', 'local_platform.'): 'control-plane display of the two serial model families',
    ('local_platform/models/cluster_qualification.py', 'local_platform.'): 'Pod qualification uses the two serial model registries',
    ('local_platform/vla/policy.py', 'local_platform.vla.'): 'vla.source_identity seeds the selected adapter',
}
# A plain variable module name loads pinned upstream packages, except the external
# host's operator-configured factory, which the external model version binds.
VARIABLE_IMPORT_SITES = {
    'local_platform/cluster_pod/handlers.py',  # Fixed CLI/NATIVE registries, seeded by source_files().
    'local_platform/external_policy/worker.py',
    'local_platform/generation/maniskill_shared/replay_runtime.py',
    'local_platform/generation/robocasa_mimicgen_drawers/runtime.py',
    'local_platform/generation/robocasa_mimicgen_runtime.py',
    'local_platform/generation/robocasa_mimicgen_tasks_runtime.py',
    'local_platform/robocasa_execution/native.py',
}


def test_every_computed_repository_import_has_a_declared_seed():
    prefixed, variable = set(), set()
    for path in sorted((ROOT / 'local_platform').rglob('*.py')):
        name = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            argument = node.args[0]
            if called not in {'import_module', '__import__'} or isinstance(argument, ast.Constant):
                continue
            head = (argument.left if isinstance(argument, ast.BinOp)
                    else argument.values[0] if isinstance(argument, ast.JoinedStr) else None)
            while isinstance(head, ast.BinOp) and isinstance(head.op, ast.Add):
                head = head.left
            if head is None:
                variable.add(name)
            elif isinstance(head, ast.Constant) and str(head.value).startswith('local_platform.'):
                prefixed.add((name, head.value))
    assert prefixed == set(COMPUTED_REPOSITORY_IMPORTS)
    assert variable == VARIABLE_IMPORT_SITES


def test_generation_worker_identity_covers_its_whole_import_closure():
    # Providers are imported dynamically after their own identity check.
    from local_platform.generation.identity import worker_code_sources
    listed = worker_code_sources(ROOT)
    assert sorted(required(listed) - set(listed)) == []


def test_cluster_worker_inventory_seeds_every_trusted_dynamic_handler():
    from local_platform.cluster_pod.handlers import CLI_MODULES, NATIVE_SERVICES, source_files
    listed = source_files()
    modules = {*CLI_MODULES.values(), *(module for module, _name in NATIVE_SERVICES.values())}
    modules.update(('local_platform.robocasa_execution.model_registry', 'local_platform.robotwin_execution.model_registry'))
    assert {name.replace('.', '/') + '.py' for name in modules} <= set(listed)
    assert sorted(required(listed) - set(listed)) == []


def test_lerobot_export_identity_covers_its_whole_import_closure():
    from local_platform.generation.export_identity import code_sources
    listed = code_sources(ROOT)
    assert listed == sorted(set(listed))
    assert sorted(required(listed) - set(listed)) == []


def _write(root, name, text=''):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_execution_dependencies_follow_non_native_imports_too(tmp_path):
    for name in ('local_platform/__init__.py', 'local_platform/native/__init__.py', 'local_platform/shared/__init__.py',
                 'local_platform/native/source_identity.py', 'local_platform/shared/media.py', 'local_platform/unused.py'):
        _write(tmp_path, name)
    _write(tmp_path, 'local_platform/caller.py', 'from local_platform.native import helper\nimport local_platform.other\n')
    _write(tmp_path, 'local_platform/other.py', 'from local_platform import unused\n')
    _write(tmp_path, 'local_platform/native/helper.py', 'def f():\n    from ..shared.media import recorder\n')
    _write(tmp_path, 'config/inputs.json', json.dumps({}))
    listed = ['local_platform/caller.py', 'config/inputs.json']
    actual = with_execution_dependencies(tmp_path, listed)
    assert actual == sorted({
        'config/inputs.json', 'local_platform/__init__.py', 'local_platform/caller.py',
        'local_platform/native/__init__.py', 'local_platform/native/helper.py',
        'local_platform/native/source_identity.py', 'local_platform/shared/__init__.py', 'local_platform/shared/media.py',
        'local_platform/other.py', 'local_platform/unused.py'})
    # The independent reader also follows the caller's non-native imports.
    assert required(actual, tmp_path) <= set(actual)
    assert 'local_platform/other.py' in actual


def test_execution_dependencies_reject_missing_sources(tmp_path):
    _write(tmp_path, 'local_platform/native/source_identity.py')
    with pytest.raises(ValueError, match='ordinary file'):
        with_execution_dependencies(tmp_path, ['local_platform/missing.py'])
