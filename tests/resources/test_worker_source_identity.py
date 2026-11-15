"""Worker identity follows execution imports and gates native work before startup."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from local_platform.native.worker_identity import worker_sources, worker_code_identity

ROOT = Path(__file__).resolve().parents[2]
DEPENDENCIES = {
    'asset_inspection': 'local_platform/native/worker_identity.py',
    'scene_composition': 'local_platform/resources/models.py',
    'composed_tasks': 'local_platform/scene_composition/worker.py',
    'resource_execution': 'local_platform/generation/portable/task.py',
    'resource_evaluation': 'local_platform/models/policy_client.py',
}


@pytest.mark.parametrize('family', DEPENDENCIES)
def test_worker_entry_closure_contains_dependency_and_excludes_control_plane(family):
    module = 'local_platform.' + family + '.worker'
    sources = worker_sources(module)
    assert DEPENDENCIES[family] in sources
    assert 'local_platform/' + family + '/__init__.py' in sources
    assert 'local_platform/' + family + '/service.py' not in sources
    assert 'local_platform/' + family + '/api.py' not in sources
    assert not {'local_platform/resources/api.py', 'local_platform/resources/service.py'} & set(sources)
    if family == 'resource_evaluation':
        assert {'local_platform/integration/checkpoint_mapping.py', 'local_platform/rpc/policy_pb2.py',
                'local_platform/rpc/policy_pb2_grpc.py'} <= set(sources)


@pytest.mark.parametrize('family', DEPENDENCIES)
def test_transitive_execution_changes_invalidate_worker_but_service_changes_do_not(tmp_path, family):
    module = 'local_platform.' + family + '.worker'
    for name in worker_sources(module):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    before = worker_code_identity(module, tmp_path)
    service = tmp_path / 'local_platform' / family / 'service.py'
    service.write_text('raise AssertionError("control-plane source is not an execution dependency")\n')
    assert worker_code_identity(module, tmp_path) == before
    dependency = tmp_path / DEPENDENCIES[family]
    dependency.write_text(dependency.read_text() + '\n# changed execution contract\n')
    assert worker_code_identity(module, tmp_path) != before


REQUESTS = {
    'asset_inspection': {'entrypoint': '/unused/model.xml', 'steps': 1},
    'scene_composition': {'scene': {}, 'nodes': [], 'steps': 1, 'seed': 0},
    'composed_tasks': {'operation': 'sample', 'composition': {}, 'task': {}},
    'resource_execution': {'operation': 'sample', 'settings': {}},
}


@pytest.mark.parametrize('family', REQUESTS)
@pytest.mark.parametrize('identity', [None, '0' * 64])
def test_worker_rejects_missing_or_changed_frozen_code_before_native_work(monkeypatch, family, identity):
    module = importlib.import_module('local_platform.' + family + '.worker')
    monkeypatch.setattr(module, 'runtime_identity', lambda: pytest.fail('native runtime must not be reached'))
    request = dict(REQUESTS[family])
    if identity is not None:
        request['implementation_sha256'] = identity
    with pytest.raises(ValueError, match='implementation differs from the frozen request'):
        module.execute(request)


@pytest.mark.parametrize('family', DEPENDENCIES)
def test_runtime_sources_equal_complete_worker_inventory(family):
    pytest.importorskip('mujoco')
    module = importlib.import_module('local_platform.' + family + '.worker')
    sources = module.runtime_identity()['sources']
    expected = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                for name in worker_sources(module.__name__)}
    assert sources == expected


@pytest.mark.parametrize('family', ['asset_inspection', 'scene_composition', 'composed_tasks'])
def test_service_freezes_its_fixed_worker_without_importing_native_runtime(tmp_path, monkeypatch, family):
    from local_platform.asset_inspection import service
    instance = SimpleNamespace(python='python', _gate_fd=10, worker_module='local_platform.' + family + '.worker')
    observed = []
    def run(command, **kwargs):
        observed.append(json.loads(Path(command[-2]).read_text()))
        Path(command[-1]).write_text('{"ok":true}')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(service.subprocess, 'run', run)
    assert service.AssetInspectionService._run_worker(instance, {'steps': 1}, tmp_path) == {'ok': True}
    assert observed == [{'steps': 1, 'implementation_sha256': worker_code_identity(instance.worker_module)}]


def test_resource_service_freezes_portable_worker(tmp_path, monkeypatch):
    from local_platform.resource_execution import service
    instance = SimpleNamespace(python='python', directory=tmp_path)
    observed = []
    def run(command, **kwargs):
        observed.append(json.loads(Path(command[-2]).read_text()))
        Path(command[-1]).write_text('{"ok":true}')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(service.subprocess, 'run', run)
    assert service.ResourceExecutionService._run_worker(instance, {'operation': 'sample'}) == {'ok': True}
    assert observed == [{'operation': 'sample', 'implementation_sha256':
                         worker_code_identity('local_platform.resource_execution.worker')}]
