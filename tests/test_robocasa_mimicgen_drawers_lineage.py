import copy

import pytest

from local_platform.generation import robocasa_mimicgen_drawers_lineage as lineage
from local_platform.generation.source_replay import source_family


def bound_plan(task_id='OpenDrawer'):
    source = dict(id=lineage.SOURCE_IDS[task_id], task_id=task_id, benchmark_id='robocasa',
        robot_id='PandaOmron', control_mode='HYBRID_MOBILE_BASE_OSC_POSE', sha256='a' * 64)
    official = dict(source=source, episodes=[dict(key=f'episode_{i:06d}') for i in range(10)])
    adapted = dict(task_id=task_id, source_id=source['id'], source_identity=official, sha256='b' * 64,
        selected_episodes=[dict(hdf5_demo=f'demo_{i}', source_episode=f'episode_{i:06d}') for i in range(10)])
    prepared = dict(sha256='c' * 64, source_input_sha256=adapted['sha256'],
        interface_name='MG_' + task_id, interface_type='robosuite', demo_keys=[f'demo_{i}' for i in range(10)])
    return dict(recipe=dict(id=f'robocasa.{task_id}.mimicgen.v1', task_id=task_id,
        provider='robocasa_mimicgen_drawers', benchmark_id='robocasa', robot_id='PandaOmron',
        method='DEMO_AUGMENT', source_kind='official', backend_id='mujoco',
        control_mode='HYBRID_MOBILE_BASE_OSC_POSE'), request=dict(seed=42),
        execution=dict(official_source=official, mimicgen_input=adapted, mimicgen_prepared=prepared))


def episode(spec):
    source = spec['execution']['official_source']['source']
    return dict(task_id=source['task_id'], quality=dict(steps=3), provenance=dict(
        provider='robocasa_mimicgen_drawers', generation_method='DEMO_AUGMENT', task_id=source['task_id'],
        source_id=source['id'], source_sha256=source['sha256'], input_sha256='b' * 64,
        prepared_sha256='c' * 64, source_demo_keys=['demo_1', 'demo_4'], source_demo_inds=[0, 3],
        source_demo_labels=[0, 0, 3], valid_source_demo_keys=[f'demo_{i}' for i in range(1, 10)],
        excluded_source_demo_keys=['demo_0']))


@pytest.mark.parametrize('task_id', ['OpenDrawer', 'CloseDrawer'])
def test_ownership_matches_official_replay_and_actual_filtered_demo_keys(task_id):
    spec = bound_plan(task_id)
    family = lineage.families(spec)
    assert lineage.validate_episode(spec, episode(spec)) == family['pool_family']
    replay = copy.deepcopy(spec)
    replay['recipe']['method'] = 'SOURCE_REPLAY'
    for index in range(10):
        assert source_family(replay, index) in family['source_families'].values()


def test_task_pools_and_individual_families_stay_distinct():
    opened, closed = [lineage.families(bound_plan(task)) for task in ('OpenDrawer', 'CloseDrawer')]
    assert opened['pool_family'] != closed['pool_family']
    assert not set(opened['source_families'].values()) & set(closed['source_families'].values())


@pytest.mark.parametrize('field', ['id', 'task_id', 'provider', 'robot_id', 'backend_id', 'source_kind', 'method', 'control_mode'])
def test_wrong_recipe_binding_fails_closed(field):
    spec = bound_plan()
    spec['recipe'][field] = 'other'
    with pytest.raises(ValueError):
        lineage.families(spec)


@pytest.mark.parametrize('changed', ['pool_order', 'pool_duplicate', 'pool_length', 'pool_unknown',
                                    'source_task', 'adapted_task', 'prepared_interface', 'prepared_input'])
def test_wrong_or_cross_task_input_fails_closed(changed):
    spec = bound_plan()
    execution = spec['execution']
    rows = execution['mimicgen_input']['selected_episodes']
    if changed == 'pool_order':
        rows.reverse()
    elif changed == 'pool_duplicate':
        rows[1] = copy.deepcopy(rows[0])
    elif changed == 'pool_length':
        rows.pop()
    elif changed == 'pool_unknown':
        rows[0]['source_episode'] = 'episode_000010'
    elif changed == 'source_task':
        execution['official_source']['source']['task_id'] = 'CloseDrawer'
    elif changed == 'adapted_task':
        execution['mimicgen_input']['task_id'] = 'CloseDrawer'
    elif changed == 'prepared_interface':
        execution['mimicgen_prepared']['interface_name'] = 'MG_CloseDrawer'
    else:
        execution['mimicgen_prepared']['source_input_sha256'] = 'd' * 64
    with pytest.raises(ValueError):
        lineage.families(spec)


@pytest.mark.parametrize('field,value', [
    ('task_id', 'CloseDrawer'), ('source_id', lineage.SOURCE_IDS['CloseDrawer']),
    ('provider', 'robocasa_mimicgen'), ('input_sha256', 'd' * 64), ('prepared_sha256', 'd' * 64),
    ('source_demo_keys', ['demo_0', 'demo_4']), ('source_demo_inds', [0, 99]),
    ('source_demo_labels', [0, 0, 1]), ('source_demo_labels', [0]),
    ('valid_source_demo_keys', ['demo_1', 'demo_2', 'demo_3', 'demo_4']),
    ('excluded_source_demo_keys', []),
])
def test_actual_lineage_must_match_filtered_pool_and_per_action_labels(field, value):
    spec = bound_plan()
    metadata = episode(spec)
    metadata['provenance'][field] = value
    with pytest.raises(ValueError):
        lineage.validate_episode(spec, metadata)
