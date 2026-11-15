"""CPU lineage fixtures retain raw parser versus actual randomized ranges."""
import copy

import pytest

from local_platform.generation import robocasa_mimicgen_multi_door_lineage as lineage
from local_platform.generation import robocasa_mimicgen_multi_door_runtime as runtime
from local_platform.generation.robocasa_mimicgen_tasks_source import load_task_definition
from tests.generation.test_robocasa_mimicgen_tasks_lineage import bound_plan

TASKS = ['CloseCabinet', 'CloseFridge']


def source_ranges(count=9):
    missing = -(2**31)
    raw = [[[0, 30], [30, 60], [missing, missing], [60, 100]] if i < 4 else
           [[0, 30], [30, 60], [60, 90], [90, 120]] for i in range(count)]
    randomized = copy.deepcopy(raw)
    for row in randomized:
        for stage in range(3):
            row[stage][1] += 15
            row[stage + 1][0] = row[stage][1]
    return raw, randomized


def stage_record(one_door=True, empty_stage=None):
    raw, randomized = source_ranges()
    trace, indices, labels, executed = [], [], [], []
    for stage in range(4):
        skipped = one_door and stage >= 2
        start = len(labels)
        if not skipped and stage != empty_stage:
            index = [0, 1, 4, 5][stage]
            indices.append(index)
            labels.append(index)
            executed.append(stage)
        trace.append(dict(stage_index=stage, skipped=skipped,
                          action_start=start, action_end=len(labels)))
    return dict(dynamic_stage_trace=trace, executed_stage_indices=executed,
        source_subtask_indices=raw, randomized_source_subtask_indices=randomized,
        source_demo_inds=indices, source_demo_labels=labels)


@pytest.fixture
def frozen_dynamic_bindings(monkeypatch):
    def task_binding(task_id):
        value = copy.deepcopy(load_task_definition(task_id))
        value['runtime'].update(input_sha256='b' * 64, prepared=dict(sha256='c' * 64))
        return value, value['runtime']
    monkeypatch.setattr(lineage, 'task_binding', task_binding)
    monkeypatch.setattr(runtime, 'task_binding', task_binding)


def episode(spec, *, one_door=True, empty_stage=None):
    source = spec['execution']['official_source']['source']
    observed = stage_record(one_door, empty_stage)
    valid = [f'demo_{i}' for i in range(1, 10)]
    return dict(task_id=source['task_id'], quality=dict(steps=len(observed['source_demo_labels'])),
        provenance=dict(provider=spec['recipe']['provider'], generation_method='DEMO_AUGMENT',
            task_id=source['task_id'], source_id=source['id'], source_sha256=source['sha256'],
            input_sha256='b'*64, prepared_sha256='c'*64,
            source_demo_keys=[valid[i] for i in observed['source_demo_inds']],
            valid_source_demo_keys=valid, excluded_source_demo_keys=['demo_0'], **observed))


@pytest.mark.parametrize('task_id', TASKS)
@pytest.mark.parametrize('one_door,empty_stage', [(True, None), (False, None), (False, 2)])
def test_actual_nonempty_stage_lineage_preserves_whole_pool(frozen_dynamic_bindings, task_id, one_door, empty_stage):
    spec = bound_plan(task_id)
    metadata = episode(spec, one_door=one_door, empty_stage=empty_stage)
    family = lineage.families(spec)
    assert lineage.validate_episode(spec, metadata) == family['pool_family']
    assert len(family['source_families']) == 10
    assert len(metadata['provenance']['source_demo_inds']) == (2 if one_door else 3 if empty_stage is not None else 4)


@pytest.mark.parametrize('change', ['padded_indices', 'stage_order', 'skip', 'bounds',
    'labels', 'executed', 'unavailable_terminal_source', 'randomized_offset', 'no_sources_for_empty_stage'])
def test_fabricated_or_ineligible_dynamic_segments_fail_closed(change):
    p = stage_record(False, 2 if change == 'no_sources_for_empty_stage' else None)
    valid = [f'demo_{i}' for i in range(1, 10)]
    if change == 'padded_indices': p['source_demo_inds'].append(0)
    elif change == 'stage_order': p['dynamic_stage_trace'][1]['stage_index'] = 2
    elif change == 'skip': p['dynamic_stage_trace'][1]['skipped'] = True
    elif change == 'bounds': p['dynamic_stage_trace'][1]['action_start'] = 0
    elif change == 'labels': p['source_demo_labels'][1] = 0
    elif change == 'executed': p['executed_stage_indices'] = [0, 1]
    elif change == 'unavailable_terminal_source':
        p['source_demo_inds'][-1] = p['source_demo_labels'][-1] = 0
    elif change == 'randomized_offset': p['randomized_source_subtask_indices'][0][0][1] += 100
    else:
        p['source_subtask_indices'] = [copy.deepcopy(p['source_subtask_indices'][0]) for _ in valid]
        p['randomized_source_subtask_indices'] = [copy.deepcopy(p['randomized_source_subtask_indices'][0]) for _ in valid]
    with pytest.raises(ValueError):
        lineage.validate_dynamic_stages(p, len(p['source_demo_labels']), valid)


def test_raw_terminal_range_is_not_runtime_source_eligibility():
    p = stage_record()
    valid = [f'demo_{i}' for i in range(1, 10)]
    eligible = lineage.validate_dynamic_stages(p, 2, valid)
    assert p['source_subtask_indices'][0][2] == [-(2**31), -(2**31)]
    assert p['source_subtask_indices'][0][3] == [60, 100]
    assert p['randomized_source_subtask_indices'][0][3][0] < 0
    assert eligible[:2] == [valid, valid]
    assert eligible[2:] == [valid[4:], valid[4:]]


def test_exact_task_families_stay_distinct(frozen_dynamic_bindings):
    first, second = [lineage.families(bound_plan(task)) for task in TASKS]
    assert first['pool_family'] != second['pool_family']
    assert not set(first['source_families'].values()) & set(second['source_families'].values())
