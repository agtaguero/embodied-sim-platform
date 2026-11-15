import copy

import pytest

from local_platform.generation import robocasa_mimicgen_tasks_lineage as lineage
from local_platform.generation.source_replay import source_family
from local_platform.generation import robocasa_mimicgen_tasks_runtime as runtime
from local_platform.generation.robocasa_mimicgen_tasks_source import load_task_definition

TASKS = ['CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine']


@pytest.fixture(autouse=True)
def frozen_bindings(monkeypatch):
    def task_binding(task_id):
        value = copy.deepcopy(load_task_definition(task_id))
        value['runtime'].update(input_sha256='b' * 64,
            prepared=dict(sha256='c' * 64))
        return value, value['runtime']
    monkeypatch.setattr(lineage, 'task_binding', task_binding)
    monkeypatch.setattr(runtime, 'task_binding', task_binding)


def bound_plan(task_id='CloseFridgeDrawer'):
    definition = load_task_definition(task_id)
    source = copy.deepcopy(definition['source'])
    official = dict(source=source, episodes=[dict(key=f'episode_{i:06d}') for i in range(10)])
    adapted = dict(task_id=task_id, source_id=source['id'], source_identity=official, sha256='b' * 64,
        selected_episodes=[dict(hdf5_demo=f'demo_{i}', source_episode=f'episode_{i:06d}') for i in range(10)])
    prepared = dict(sha256='c' * 64, source_input_sha256=adapted['sha256'],
        interface_name='MG_' + task_id, interface_type='robosuite', demo_keys=[f'demo_{i}' for i in range(10)])
    return dict(recipe=dict(id=f'robocasa.{task_id}.mimicgen.v1', task_id=task_id,
        provider=definition['runtime']['provider_id'], benchmark_id='robocasa', robot_id='PandaOmron',
        method='DEMO_AUGMENT', source_kind='official', backend_id='mujoco',
        control_mode='HYBRID_MOBILE_BASE_OSC_POSE'), request=dict(seed=42),
        execution=dict(official_source=official, mimicgen_input=adapted, mimicgen_prepared=prepared))


def episode(spec):
    source = spec['execution']['official_source']['source']
    single = len(load_task_definition(source['task_id'])['runtime']['official_subtasks']) == 1
    repeated = source['task_id'] in ('SlideToasterOvenRack', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven')
    indices = [0] if single else [0, 0] if repeated else [0, 3]
    return dict(task_id=source['task_id'], quality=dict(steps=3), provenance=dict(
        provider=spec['recipe']['provider'], generation_method='DEMO_AUGMENT', task_id=source['task_id'],
        source_id=source['id'], source_sha256=source['sha256'], input_sha256='b' * 64,
        prepared_sha256='c' * 64, source_demo_keys=[f'demo_{index+1}' for index in indices],
        source_demo_inds=indices, source_demo_labels=[indices[0], indices[0], indices[-1]],
        valid_source_demo_keys=[f'demo_{i}' for i in range(1, 10)],
        excluded_source_demo_keys=['demo_0']))


@pytest.mark.parametrize('task_id', TASKS)
def test_ownership_matches_official_replay_and_actual_filtered_demo_keys(task_id):
    spec = bound_plan(task_id)
    family = lineage.families(spec)
    assert lineage.validate_episode(spec, episode(spec)) == family['pool_family']
    replay = copy.deepcopy(spec)
    replay['recipe']['method'] = 'SOURCE_REPLAY'
    for index in range(10):
        assert source_family(replay, index) in family['source_families'].values()


@pytest.mark.parametrize('tasks', [TASKS[:2], ['OpenDishwasher', 'CloseDishwasher'], ['OpenMicrowave', 'CloseMicrowave'], ['OpenStandMixerHead', 'CloseStandMixerHead'], ['OpenElectricKettleLid', 'CloseElectricKettleLid'], ['TurnOnElectricKettle', 'OpenElectricKettleLid'], ['TurnOnElectricKettle', 'CloseElectricKettleLid'], ['TurnOnSinkFaucet', 'TurnOffSinkFaucet'], ['AdjustWaterTemperature', 'TurnSinkSpout'], ['AdjustWaterTemperature', 'TurnOnSinkFaucet'], ['TurnSinkSpout', 'TurnOffSinkFaucet'], ['TurnOnMicrowave', 'TurnOffMicrowave'], ['TurnOnMicrowave', 'OpenMicrowave'], ['TurnOnStove', 'TurnOffStove'], ['PreheatOven', 'TurnOnStove'], ['PreheatOven', 'OpenOven'], ['TurnOnToaster', 'PreheatOven'], ['TurnOnToaster', 'TurnSinkSpout'], ['AdjustToasterOvenTemperature', 'TurnOnToasterOven'], ['AdjustToasterOvenTemperature', 'SlideToasterOvenRack'], ['TurnOnToasterOven', 'TurnOnToaster'], ['OpenBlenderLid', 'CloseBlenderLid'], ['TurnOnBlender', 'OpenBlenderLid'], ['TurnOnBlender', 'CloseBlenderLid'], ['CoffeeServeMug', 'CoffeeSetupMug'], ['CoffeeSetupMug', 'StartCoffeeMachine']])
def test_task_pools_and_individual_families_stay_distinct(tasks):
    opened, closed = [lineage.families(bound_plan(task)) for task in tasks]
    assert opened['pool_family'] != closed['pool_family']
    assert not set(opened['source_families'].values()) & set(closed['source_families'].values())


@pytest.mark.parametrize('task_id', ['SlideToasterOvenRack', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven'])
def test_same_source_across_stages_preserves_the_whole_pool_family(task_id):
    spec = bound_plan(task_id)
    metadata = episode(spec)
    metadata['provenance'].update(source_demo_keys=['demo_1', 'demo_1'],
        source_demo_inds=[0, 0], source_demo_labels=[0, 0, 0])
    expected = lineage.families(spec)
    assert lineage.validate_episode(spec, metadata) == expected['pool_family']
    assert len(expected['source_families']) == 10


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
        execution['official_source']['source']['task_id'] = 'OpenFridgeDrawer'
    elif changed == 'adapted_task':
        execution['mimicgen_input']['task_id'] = 'OpenFridgeDrawer'
    elif changed == 'prepared_interface':
        execution['mimicgen_prepared']['interface_name'] = 'MG_OpenFridgeDrawer'
    else:
        execution['mimicgen_prepared']['source_input_sha256'] = 'd' * 64
    with pytest.raises(ValueError):
        lineage.families(spec)


@pytest.mark.parametrize('field,value', [
    ('task_id', 'OpenFridgeDrawer'), ('source_id', 'other-source'),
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


@pytest.mark.parametrize('task_id', ['TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnBlender', 'StartCoffeeMachine'])
def test_single_terminal_stage_rejects_an_invented_second_source_segment(task_id):
    spec = bound_plan(task_id)
    metadata = episode(spec)
    assert lineage.validate_episode(spec, metadata) == lineage.families(spec)['pool_family']
    metadata['provenance'].update(source_demo_keys=['demo_1', 'demo_4'], source_demo_inds=[0, 3])
    with pytest.raises(ValueError, match='source demo lineage'):
        lineage.validate_episode(spec, metadata)
