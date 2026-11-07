"""Path-helper drift invalidates frozen execution and model qualification.

Only synthetic sources and temporary qualification databases are used; these
tests never launch a simulator or claim native/model acceptance.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from local_platform.protocol_execution import native as libero_native, worker as libero_worker
from local_platform.robotwin_execution import native as robotwin_native, model_registry as robotwin_registry
from local_platform.robocasa_execution import model_registry as robocasa_registry
from test_protocol_execution_native import request_for
from test_robotwin_model_registry import service as robotwin_service, ready as robotwin_ready
from test_robocasa_model_registry import service as robocasa_service, ready as robocasa_ready

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'local_platform/runtime_paths.py'
INPUT_PATHS = {'robotwin': robotwin_registry._input_paths, 'robocasa': robocasa_registry._input_paths}


def redirect_helper_hash(monkeypatch, module, attribute, temporary):
    original = getattr(module, attribute)
    temporary.write_bytes(HELPER.read_bytes())
    monkeypatch.setattr(module, attribute, lambda path: original(temporary if Path(path) == HELPER else path))


def test_libero_worker_rejects_path_helper_drift_before_native_launch(tmp_path, monkeypatch):
    from local_platform.runners import libero
    monkeypatch.setattr(libero, 'source_identity', lambda _: {'source_path': str(tmp_path)})
    monkeypatch.setattr(libero_native, 'REFERENCE_SOURCE_FILES', {})
    packages = ('numpy', 'mujoco', 'robosuite', 'torch', 'grpcio', 'protobuf', 'pillow')
    monkeypatch.setattr(libero_native.importlib.metadata, 'distributions', lambda: [
        SimpleNamespace(metadata={'Name': name}, version='synthetic') for name in packages])
    helper = tmp_path / 'runtime_paths.py'
    redirect_helper_hash(monkeypatch, libero_native, 'file_hash', helper)
    frozen = libero_native.runtime_identity(str(tmp_path))
    key = 'local_platform/runtime_paths.py'
    assert frozen['sources'][key] == hashlib.sha256(helper.read_bytes()).hexdigest()
    request = request_for(tmp_path / 'output')
    request['runtime_identity'] = frozen
    monkeypatch.setattr(libero_worker, 'runtime_identity', libero_native.runtime_identity)
    libero_worker.inputs(request)
    helper.write_bytes(helper.read_bytes() + b'\n# synthetic helper drift\n')
    assert libero_native.runtime_identity(str(tmp_path))['sha256'] != frozen['sha256']
    with pytest.raises(ValueError, match='frozen execution identity'):
        libero_worker.inputs(request)
    assert not (tmp_path / 'output').exists()


def test_robotwin_native_identity_includes_path_helper_bytes(tmp_path, monkeypatch):
    from local_platform import evaluation_protocols
    from local_platform.runners import robotwin, robocasa
    task = 'synthetic-task'
    monkeypatch.setattr(robotwin, 'source_identity', lambda _: {'source_path': str(tmp_path), 'revision': 'fixture'})
    monkeypatch.setattr(robotwin, 'asset_reason', lambda *a: '')
    monkeypatch.setattr(robocasa, 'catalog', lambda _: {'tasks': [{'id': task, 'max_episode_steps': 3}]})
    monkeypatch.setattr(evaluation_protocols, 'get_protocol', lambda _: {
        'id': 'fixture', 'sha256': 'a' * 64, 'sources': [{'revision': 'fixture', 'files': []}],
        'configurations': [{'task_id': task, 'groups': {'difficulty': 'easy'}, 'max_steps': 3}]})
    monkeypatch.setattr(robotwin, '_configuration', lambda *a: (
        {'eval_instruction': 'seen', 'camera': {'collect_head_camera': True, 'collect_wrist_camera': True}}, 'aloha-agilex'))
    monkeypatch.setattr(robotwin_native, '_asset_evidence', lambda *a: {'synthetic': True})
    monkeypatch.setattr(robotwin_native.importlib.metadata, 'distributions', lambda: [])
    helper = tmp_path / 'runtime_paths.py'
    redirect_helper_hash(monkeypatch, robotwin_native, '_sha', helper)
    frozen = robotwin_native.inspect_runtime(tmp_path, task, 'easy')[2]
    key = 'local_platform/runtime_paths.py'
    assert frozen['platform_source_sha256'][key] == hashlib.sha256(helper.read_bytes()).hexdigest()
    helper.write_bytes(helper.read_bytes() + b'\n# synthetic helper drift\n')
    current = robotwin_native.inspect_runtime(tmp_path, task, 'easy')[2]
    assert current['platform_source_sha256'][key] != frozen['platform_source_sha256'][key]
    expected = deepcopy(frozen)
    expected['platform_source_sha256'][key] = current['platform_source_sha256'][key]
    assert current == expected  # All non-helper identity fields remain fixed.


@pytest.mark.parametrize('profile', ['robotwin', 'robocasa'])
def test_ready_qualification_rejects_path_helper_drift(profile, request, tmp_path, monkeypatch):
    service = request.getfixturevalue(profile + '_service')
    registry = {'robotwin': robotwin_registry, 'robocasa': robocasa_registry}[profile]
    ready = {'robotwin': robotwin_ready, 'robocasa': robocasa_ready}[profile]
    helper = tmp_path / 'qualified-runtime_paths.py'
    helper.write_bytes(HELPER.read_bytes())
    lightweight = registry._input_paths  # Existing temporary fixture inputs.
    binding = dict(service.test.binding)
    if profile == 'robotwin':
        source, model = tmp_path / 'source', tmp_path / 'model'
        source.mkdir(); model.mkdir()
        (model / 'installation.json').write_text(json.dumps({'files': []}))
        binding.update(source_root=str(source), model_root=str(model), source_files_sha256={}, tokenizer_path=str(helper))
    actual = set(map(str, INPUT_PATHS[profile](binding, service.test.config, {})))
    assert str(HELPER) in actual
    monkeypatch.setattr(registry, '_input_paths', lambda *args: [*lightweight(*args), helper])
    model = ready(service)
    assert model['status'] == 'READY'
    proof = Path(model['qualification_path']).read_bytes()
    helper.write_bytes(helper.read_bytes() + b'\n# synthetic helper drift\n')
    monkeypatch.setattr(registry, '_runtime_identity', lambda *a: pytest.fail('status must not start a runtime'))
    current = service.model(model['id'])
    assert current['status'] == 'BLOCKED' and current['qualified_status'] == 'READY'
    assert Path(model['qualification_path']).read_bytes() == proof
    assert service.models._get('models', model['id'])['status'] == 'READY'
    with pytest.raises(HTTPException) as error:
        service.binding(model['id'])
    assert error.value.status_code == 409
