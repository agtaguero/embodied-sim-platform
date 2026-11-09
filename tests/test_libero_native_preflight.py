"""Freeze each source of execution identity; fixtures never grant admission."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from local_platform.evaluation_protocols import expand_plan
from local_platform.libero_execution import preflight


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    # Mirror only small checked-in inputs read by the preflight, not environments.
    project = Path(__file__).resolve().parents[1]
    paths = list((project / 'local_platform/libero_execution').glob('*.py'))
    paths += [project / 'local_platform' / name for name in (
        'protocol_execution/reference.py', 'protocol_execution/metric_evidence.py', 'protocol_execution/contract.py',
        'runners/libero.py', 'native_execution_service.py', 'native_rpc_invocation.py', 'native_policy_rpc.py',
        'native_episode_media.py', 'native_processes.py', 'native_input_identity.py', 'media.py', 'runtime_identity.py',
        'runtime_paths.py', 'model_control.py', 'model_entry/control.py')]
    paths += list((project / 'config/runtime-specs/libero').glob('*.txt'))
    paths.append(project / 'config/runtime-specs/libero/source.json')
    for source in paths:
        target = tmp_path / source.relative_to(project); target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    tool = tmp_path / '.runtimes/tools/bin/ffmpeg'; tool.parent.mkdir(parents=True); tool.write_bytes(b'fixture')
    plan = expand_plan(preflight.PROTOCOL_ID, groups={'suite': ['libero_10']}, overrides={'episodes': 1})
    inputs = {'source': {'assets': 'a' * 64},
              'tasks': [{'task_id': row['task_id'], 'language': 'fixture'} for row in plan['configurations']]}
    calls = []
    def binding(identifier, *, verify_weights):
        calls.append((identifier, verify_weights))
        return {'model_manifest_sha256': 'b' * 64, 'runtime': {'python_version': '3.10.12'}}
    models = NS(directory=tmp_path, model=lambda _: {'algorithm': 'oft-libero10', 'source': {'source_revision': 'c' * 40}},
                pretrained_binding=binding)
    monkeypatch.setattr(preflight, 'verify_source', lambda *args: None)
    monkeypatch.setattr(preflight, 'inspect_environment', lambda project, runtime, **kwargs: {'fixture_runtime': runtime})
    monkeypatch.setattr(preflight, 'driver_identity', lambda: {'loaded_version': 'fixture'})
    monkeypatch.setattr(preflight.subprocess, 'run', lambda *args, **kwargs: NS(stdout=json.dumps(inputs)))
    return tmp_path, models, plan, inputs, calls


def test_current_model_bytes_native_inputs_and_tool_are_bound_once(fixture):
    project, models, plan, inputs, calls = fixture
    frozen = preflight.freeze(project, models, plan, 'model-A')
    assert calls == [('model-A', True)] and frozen['model_id'] == 'model-A'
    assert frozen['inputs'] == inputs and set(frozen['environments']) == {'libero', 'policy-oft'}
    assert frozen['model']['manifest_path'] == str(project / 'models/model-A/manifest.json')
    assert not frozen['official_score_available']
    original = frozen['sha256']
    inputs['source']['assets'] = 'changed'
    assert preflight.freeze(project, models, plan, 'model-A')['sha256'] != original


@pytest.mark.parametrize('name', ['local_platform/native_execution_service.py', '.runtimes/tools/bin/ffmpeg'])
def test_changed_executable_input_invalidates_frozen_identity(fixture, name):
    project, models, plan, _, _ = fixture
    first = preflight.freeze(project, models, plan, 'model-A')
    (project / name).write_bytes(b'changed fixture')
    assert preflight.freeze(project, models, plan, 'model-A')['sha256'] != first['sha256']


def test_native_task_reordering_is_rejected(fixture):
    project, models, plan, inputs, _ = fixture
    inputs['tasks'].reverse()
    with pytest.raises(ValueError, match='task order'): preflight.freeze(project, models, plan, 'model-A')
