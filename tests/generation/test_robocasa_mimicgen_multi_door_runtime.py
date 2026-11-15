"""Dynamic task bindings keep the existing strict input/runtime checks."""
import copy
import json

import pytest

from local_platform.generation import robocasa_mimicgen_multi_door_runtime as runtime
from local_platform.generation import robocasa_mimicgen_tasks_runtime as fixed_runtime
from tests.generation.test_robocasa_mimicgen_tasks_runtime import make_bound_input


@pytest.fixture(params=['CloseCabinet', 'CloseFridge'])
def dynamic_input(tmp_path, monkeypatch, request):
    return make_bound_input(tmp_path, monkeypatch, request.param, runtime=runtime)


def test_exact_dynamic_binding_and_fresh_verification(dynamic_input):
    f = dynamic_input
    result = runtime.verify_execution(f.spec)
    assert result['mimicgen_runtime']['task_id'] == f.task_id
    assert f.fresh_calls == [False, True]
    stages = result['mimicgen_runtime']['official_subtasks']
    assert [v['effective']['object_ref'] for v in stages] == ['door_1', 'door_1', 'door_2', 'door_2']
    assert [v['effective']['subtask_term_signal'] for v in stages] == [
        'stage_contact_door_1', 'stage_close_door_1', 'stage_contact_door_2', None]
    assert [v['effective']['subtask_term_offset_range'] for v in stages] == [[10, 20]] * 3 + [[0, 0]]
    assert all(v['effective']['action_noise'] == 0.05 and v['effective']['selection_strategy_kwargs'] == {'nn_k': 5} for v in stages)


@pytest.mark.parametrize('changed', ['raw', 'prepared', 'provenance', 'template', 'provider', 'stage_count'])
def test_dynamic_binding_rejects_changed_input_or_task(dynamic_input, changed):
    f = dynamic_input
    if changed in {'raw', 'prepared', 'provenance', 'template'}:
        getattr(f, changed).write_bytes(b'changed')
    else:
        value = json.loads(f.config.read_text())
        if changed == 'provider': value['runtime']['provider_id'] = 'robocasa_mimicgen_close_oven'
        else: value['runtime']['official_subtasks'] = value['runtime']['official_subtasks'][:2]
        f.config.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        runtime.verify_execution(f.spec)


def test_fixed_runtime_cannot_silently_accept_new_dynamic_provider(monkeypatch):
    definition = copy.deepcopy(runtime.load_task_definition('CloseCabinet'))
    monkeypatch.setattr(fixed_runtime, 'load_task_definition', lambda _: definition)
    with pytest.raises(ValueError, match='registration binding'):
        fixed_runtime.task_binding('CloseCabinet')
    with pytest.raises(ValueError, match='exact CloseCabinet or CloseFridge'):
        runtime.task_binding('CloseOven')


def test_unprepared_dynamic_input_fails_before_expensive_reads(tmp_path, monkeypatch):
    definition = copy.deepcopy(runtime.load_task_definition('CloseCabinet'))
    definition['runtime']['input_sha256'] = None
    monkeypatch.setattr(runtime, 'load_task_definition', lambda _: definition)
    monkeypatch.setattr(fixed_runtime, 'source_identity', lambda *a, **kw: pytest.fail('Unprepared source read'))
    with pytest.raises(ValueError, match='not ready'):
        runtime.execution_binding(tmp_path, 'CloseCabinet')
