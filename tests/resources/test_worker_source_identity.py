"""Worker identity follows execution imports and gates native work before startup."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from contextlib import contextmanager

import pytest

from local_platform.native.worker_identity import worker_sources, worker_code_identity

ROOT = Path(__file__).resolve().parents[2]
DEPENDENCIES = {
    'asset_inspection': 'local_platform/native/worker_identity.py',
    'scene_composition': 'local_platform/resources/models.py',
    'composed_tasks': 'local_platform/scene_composition/worker.py',
    'resource_execution': 'local_platform/portable/task.py',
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


@contextmanager
def service_worker(tmp_path, monkeypatch, family):
    from local_platform.execution_capacity import ExecutionCapacity
    from local_platform.resources.service import ResourceService
    from local_platform.resource_files.service import ResourceFileService
    names = {'asset_inspection': 'AssetInspectionService', 'scene_composition': 'SceneCompositionService',
             'composed_tasks': 'ComposedTaskService', 'resource_execution': 'ResourceExecutionService'}
    module = importlib.import_module('local_platform.' + family + '.service')
    resources = ResourceService(tmp_path)
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    inputs = resources if family == 'resource_execution' else ResourceFileService(resources, tmp_path)
    instance = getattr(module, names[family])(inputs, tmp_path, capacity=capacity)
    observed = []
    def popen(command, **kwargs):
        assert '-m' in command
        if family == 'resource_execution':
            from local_platform.cluster_pod.handlers import CLI_MODULES
            assert command[command.index('-m') + 1] == CLI_MODULES['cli.resource_execution'] == 'local_platform.resource_execution.entrypoint'
        observed.append(json.loads(Path(command[-2]).read_text()))
        assert kwargs['env']['SIM_PLATFORM_CPU_SLOTS'] == '1'
        assert kwargs['env']['CUDA_VISIBLE_DEVICES'] == ''
        assert len(kwargs['pass_fds']) == 3
        Path(command[-1]).write_text('{"ok":true}')
        process = SimpleNamespace(returncode=0, wait=lambda **_: 0)
        kwargs['started'](process)
        return process

    # This test verifies controller-side identity freezing and allocation.
    # Native process lifetime is exercised by the service integration tests.
    implementation = importlib.import_module('local_platform.' +
        ('resource_execution' if family == 'resource_execution' else 'asset_inspection') + '.service')
    monkeypatch.setattr(implementation, 'SupervisedProcess', popen)
    monkeypatch.setattr(implementation, 'reap_process', lambda _: None)
    try:
        with instance._execution('identity-check'):
            yield instance, observed
    finally:
        instance.close()
        capacity.close()
        resources.close()


@pytest.mark.parametrize('family', ['asset_inspection', 'scene_composition', 'composed_tasks'])
def test_service_freezes_its_fixed_worker_without_importing_native_runtime(tmp_path, monkeypatch, family):
    with service_worker(tmp_path, monkeypatch, family) as (instance, observed):
        assert instance._run_worker({'steps': 1}, tmp_path) == {'ok': True}
        assert observed == [{'steps': 1, 'implementation_sha256': worker_code_identity(instance.worker_module)}]


def test_resource_service_freezes_portable_worker(tmp_path, monkeypatch):
    # Controller-side identity freezing only; the host Mesa lookup has its own tests.
    from local_platform.native import software_egl_driver
    monkeypatch.setattr(software_egl_driver, 'software_environment', lambda: {'MUJOCO_GL': 'egl'})
    with service_worker(tmp_path, monkeypatch, 'resource_execution') as (instance, observed):
        assert instance._run_worker({'operation': 'sample'}) == {'ok': True}
        assert observed == [{'operation': 'sample', 'implementation_sha256':
                             worker_code_identity('local_platform.resource_execution.worker')}]


@pytest.mark.parametrize('render', [True, False])
def test_saved_state_launcher_selects_software_device_only_for_images(tmp_path, monkeypatch, render):
    from local_platform.generation import software_egl
    from local_platform.resource_execution import entrypoint, worker

    events = []
    monkeypatch.setattr(worker, '_configure_service_limits', lambda: events.append('limits'))
    monkeypatch.setattr(software_egl, 'configure_device', lambda: events.append('mesa'))
    def simulate(request):
        events.append('physics')
        return {'render': request['render']}

    monkeypatch.setattr(worker, 'execute', simulate)
    request, result = tmp_path / 'request.json', tmp_path / 'result.json'
    request.write_text(json.dumps({'render': render}))
    assert entrypoint.main([str(request), str(result)]) == 0
    assert events == (['limits', 'mesa', 'physics'] if render else ['limits', 'physics'])
    assert json.loads(result.read_text()) == {'render': render}


def test_remote_resource_failure_reports_reclaimed_attempt_and_closes_readback():
    from fastapi import HTTPException
    from local_platform.resource_execution.service import ResourceExecutionService

    ownership = []
    closed = []
    identifier = 'attempt-' + 'a' * 32

    @contextmanager
    def run(handler, invocation, *, timeout, allow_failure=False):
        assert handler == 'cli.resource_execution' and allow_failure
        try:
            yield SimpleNamespace(attempt={'state': 'failed', 'attempt_id': identifier})
        finally:
            closed.append(identifier)

    lease = SimpleNamespace(remote=True, run=run, assert_current=lambda *, failed_report: ownership.append(failed_report))
    service = SimpleNamespace(_assert_execution=lambda: lease)
    with pytest.raises(HTTPException) as error:
        ResourceExecutionService._run_worker(service, {'operation': 'sample'})
    assert error.value.status_code == 502 and identifier in error.value.detail
    assert ownership == [True] and closed == [identifier]
