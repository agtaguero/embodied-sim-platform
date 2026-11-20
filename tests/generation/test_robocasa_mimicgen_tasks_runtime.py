from local_platform.generation.robocasa_shared import source_repositories
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import h5py
import pytest

from local_platform.generation import robocasa_mimicgen_tasks_runtime as runtime
from local_platform.generation.source_replay import file_hash


@pytest.mark.parametrize('task_id,object_ref,contact,offset,noise', [
    ('OpenOven', 'handle', 'stage_contact_handle', [5, 10], 0.05),
    ('CloseOven', 'handle', 'stage_contact_door', [10, 20], 0.05),
    ('OpenToasterOvenDoor', 'handle', 'stage_contact_handle', [5, 10], 0.05),
    ('CloseToasterOvenDoor', 'handle', 'stage_contact_door', [10, 20], 0.05),
    ('OpenDishwasher', 'handle', 'stage_contact_handle', [5, 10], 0.05),
    ('CloseDishwasher', 'handle', 'stage_contact_door', [10, 20], 0.05),
    ('OpenMicrowave', 'handle', 'stage_contact_handle', [5, 10], 0.05),
    ('CloseMicrowave', 'handle', 'stage_contact_door', [10, 20], 0.05),
    ('OpenStandMixerHead', 'head', 'stage_contact_head', [10, 20], 0.05),
    ('CloseStandMixerHead', 'head', 'stage_contact_head', [10, 20], 0.05),
    ('OpenElectricKettleLid', 'button', 'stage_contact_button', [0, 5], 0.0),
    ('CloseElectricKettleLid', 'lid', 'stage_contact_lid', [0, 5], 0.0),
    ('TurnOnElectricKettle', 'switch', 'stage_contact_switch', [0, 5], 0.0),
    ('TurnOnSinkFaucet', 'handle', 'stage_contact_handle', [0, 0], 0.0),
    ('TurnOffSinkFaucet', 'handle', 'stage_contact_handle', [0, 0], 0.0),
    ('AdjustWaterTemperature', 'handle', 'stage_contact_handle', [0, 0], 0.0),
    ('TurnSinkSpout', 'spout', 'stage_contact_spout', [0, 0], 0.0),
    ('TurnOnToaster', 'lever', 'stage_contact_lever', [0, 5], 0.0),
    ('AdjustToasterOvenTemperature', 'knob', 'stage_contact_knob', [10, 20], 0.0),
    ('TurnOnToasterOven', 'knob', 'stage_contact_knob', [10, 20], 0.0),
    ('TurnOnStove', 'knob', 'stage_contact_knob', [10, 20], 0.0),
    ('TurnOffStove', 'knob', 'stage_contact_knob', [10, 20], 0.0),
    ('PreheatOven', 'knob', 'stage_contact_knob', [10, 20], 0.0),
    ('OpenBlenderLid', 'lid_handle', 'stage_contact_lid', [5, 10], 0.05),
    ('CloseBlenderLid', ('lid_handle', 'blender'), 'stage_contact_lid', [0, 3], 0.0),
    ('CoffeeServeMug', ('obj', 'coffee_machine'), 'stage_contact_obj', [10, 20], 0.05),
    ('CoffeeSetupMug', ('obj', 'coffee_machine'), 'stage_contact_obj', [10, 20], 0.05),
])
def test_task_bindings_keep_distinct_official_stages(task_id, object_ref, contact, offset, noise):
    definition = runtime.load_task_definition(task_id)
    assert definition['official_task_name'] == task_id
    stages = definition['runtime']['official_subtasks']
    assert len(stages) == 2
    if task_id in {'AdjustWaterTemperature', 'TurnSinkSpout'}:
        assert all(stage['raw']['subtask_term_offset_range'] is None for stage in stages)
    first, final = (stage['effective'] for stage in stages)
    references = object_ref if isinstance(object_ref, tuple) else (object_ref, object_ref)
    assert (first['object_ref'], final['object_ref']) == references
    assert first['subtask_term_signal'] == contact
    assert first['subtask_term_offset_range'] == offset
    assert final['subtask_term_signal'] is None
    assert final['subtask_term_offset_range'] == [0, 0]
    for stage in (first, final):
        assert stage['action_noise'] == noise
        assert stage['num_interpolation_steps'] == 5
        assert stage['selection_strategy'] == 'nearest_neighbor_interpolation'
        assert stage['selection_strategy_kwargs'] == {'nn_k': 5}
        if task_id in {'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven'}:
            assert stage['num_fixed_steps'] == 0
            assert stage['apply_noise_during_interpolation'] is False
            assert stage['pad_zero'] is None


@pytest.mark.parametrize('task_id,template_group,config_class', [
    ('OpenDishwasher', 'kitchen_doors', 'KitchenOpenDishwasher_Config'),
    ('CloseDishwasher', 'kitchen_doors', 'KitchenCloseDishwasher_Config'),
    ('OpenMicrowave', 'kitchen_doors', 'KitchenOpenMicrowave_Config'),
    ('CloseMicrowave', 'kitchen_doors', 'KitchenCloseMicrowave_Config'),
    ('OpenStandMixerHead', 'kitchen_stand_mixer', 'KitchenOpenStandMixerHead_Config'),
    ('CloseStandMixerHead', 'kitchen_stand_mixer', 'KitchenCloseStandMixerHead_Config'),
    ('OpenElectricKettleLid', 'kitchen_electric_kettle', 'OpenElectricKettleLidConfig'),
    ('CloseElectricKettleLid', 'kitchen_electric_kettle', 'CloseElectricKettleLidConfig'),
    ('TurnOnElectricKettle', 'kitchen_electric_kettle', 'TurnOnElectricKettleConfig'),
    ('TurnOnSinkFaucet', 'kitchen_sink', 'TurnOnSinkFaucet_Config'),
    ('TurnOffSinkFaucet', 'kitchen_sink', 'TurnOffSinkFaucet_Config'),
    ('AdjustWaterTemperature', 'kitchen_sink', 'AdjustWaterTemperature_Config'),
    ('TurnSinkSpout', 'kitchen_sink', 'TurnSinkSpout_Config'),
    ('TurnOnToaster', 'kitchen_toaster', 'TurnOnToasterConfig'),
    ('AdjustToasterOvenTemperature', 'kitchen_toaster_oven', 'AdjustToasterOvenTemperature_Config'),
    ('TurnOnToasterOven', 'kitchen_toaster_oven', 'TurnOnToasterOven_Config'),
    ('TurnOnMicrowave', 'kitchen_microwave', 'TurnOnMicrowave_Config'),
    ('TurnOffMicrowave', 'kitchen_microwave', 'TurnOffMicrowave_Config'),
    ('TurnOnStove', 'kitchen_stove', 'TurnOnStove_Config'),
    ('TurnOffStove', 'kitchen_stove', 'TurnOffStove_Config'),
    ('PreheatOven', 'kitchen_oven', 'PreheatOven_Config'),
    ('OpenBlenderLid', 'kitchen_blender', 'KitchenOpenBlenderLid_Config'),
    ('CloseBlenderLid', 'kitchen_blender', 'KitchenCloseBlenderLid_Config'),
    ('TurnOnBlender', 'kitchen_blender', 'KitchenTurnOnBlender_Config'),
    ('CoffeeServeMug', 'kitchen_coffee', 'CoffeeServeMug_Config'),
    ('CoffeeSetupMug', 'kitchen_coffee', 'CoffeeSetupMug_Config'),
    ('StartCoffeeMachine', 'kitchen_coffee', 'StartCoffeeMachine_Config'),
])
def test_task_has_its_own_exact_official_binding(task_id, template_group, config_class):
    definition, task = runtime.task_binding(task_id)
    assert task['official_config_class'] == config_class
    assert task['template'] == f'mimicgen/exps/templates/robocasa/single_stage/{template_group}/{task_id}.json'
    assert task['prepared']['interface_name'] == 'MG_' + task_id
    assert task['pretrain_compat']['kwargs'] == {
        'layout_ids': -2, 'style_ids': -2, 'obj_instance_split': 'pretrain'}
    assert definition['source']['task_id'] == task_id
    assert definition['source']['bootstrap_manifest'] == f'assets/{task_id}.json'
    binding = runtime.registration(task['provider_id'])
    assert [p for p in binding['sources'] if '/robocasa-mimicgen-tasks/' in p] == [
        f'config/generation/robocasa-mimicgen-tasks/{task_id}.json',
        f'config/generation/robocasa-mimicgen-tasks/assets/{task_id}.json']


@pytest.fixture(params=['CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine'])
def bound_input(tmp_path, monkeypatch, request):
    return make_bound_input(tmp_path, monkeypatch, request.param)


def make_bound_input(tmp_path, monkeypatch, task_id, *, runtime=runtime):
    from local_platform.generation import robocasa_mimicgen_tasks_runtime as shared_runtime
    definition = copy.deepcopy(runtime.load_task_definition(task_id))
    task = definition['runtime']
    source = definition['source']
    task['resolved_gripper_binding'] = dict(selection='official_environment_default',
        robots=[dict(grippers={'right': {'class_name': 'fixture.PandaGripper', 'dof': 1}})])
    for name, record in task['sources'].items():
        directory = tmp_path / '.runtimes/sources' / record['directory']
        module = directory / name / '__init__.py'
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text('# fixed fixture module\n')
    template = tmp_path / '.runtimes/sources/robocasa-mimicgen-source' / task['template']
    template.parent.mkdir(parents=True, exist_ok=True)
    template.write_text('{}')
    task['template_sha256'] = file_hash(template)
    compat = tmp_path / '.runtimes/sources/robocasa-source' / task['pretrain_compat']['source']
    compat.parent.mkdir(parents=True, exist_ok=True)
    compat.write_text('# official pretrain fixture\n')
    task['pretrain_compat']['sha256'] = file_hash(compat)
    raw = tmp_path / 'input.hdf5'
    raw.write_bytes(b'fixed retained source')
    prepared = tmp_path / task['prepared']['path']
    prepared.parent.mkdir(parents=True)
    with h5py.File(prepared, 'w') as out:
        for label in task['prepared']['demo_keys']:
            info = out.create_group(f'data/{label}/datagen_info')
            info.attrs.update(env_interface_name='MG_' + task_id, env_interface_type='robosuite')
    task['input_sha256'] = file_hash(raw)
    task['prepared'].update(sha256=file_hash(prepared), source_input_sha256=file_hash(raw))
    official = dict(source=copy.deepcopy(source), episodes=[])
    rows = []
    for row in task['selected_source_episodes']:
        official['episodes'].append(dict(key=row['source_key'], steps=row['steps'],
            state_width=row['state_width'], metadata_sha256=row['episode_metadata_sha256']))
        rows.append(dict(hdf5_demo=row['adapted_hdf5_key'], source_episode=row['source_key'],
            samples=row['steps'], ep_meta_sha256=row['episode_metadata_sha256'],
            official_forward_roundtrip_bitwise=True,
            # _array_record serializes dtype.str; these match converted inputs.
            states=dict(shape=[row['steps'], row['state_width']], dtype='<f8'),
            actions=dict(shape=[row['steps'], 12], dtype='<f8')))
    provenance = dict(schema_version='robocasa-mimicgen-input.v1', task_id=task_id, source_id=source['id'],
        sha256=file_hash(raw), source_identity=official, selection=dict(n=10, filter_key=None),
        original_published_hdf5=False, hdf5_path=str(raw), selected_episodes=rows)
    provenance_path = tmp_path / task['input_provenance']
    provenance_path.parent.mkdir(parents=True)
    provenance_path.write_text(json.dumps(provenance))
    task['input_provenance_sha256'] = file_hash(provenance_path)
    config = tmp_path / 'binding.json'
    config.write_text(json.dumps(definition))
    monkeypatch.setattr(runtime, 'load_task_definition', lambda _: json.loads(config.read_text()))
    monkeypatch.setattr(shared_runtime.software_egl, 'identity', lambda **kwargs: {'renderer': 'test-software'})
    monkeypatch.setattr(shared_runtime.software_egl, 'configure', lambda expected: expected)
    monkeypatch.setattr(shared_runtime.robocasa_mimicgen_assets, 'identity',
        lambda *a, **kw: {'manifest_sha256': kw['expected_manifest_sha256'], 'assets_verified': kw['fresh']})
    fresh_calls = []
    def source(selected_task, root, *, fresh):
        assert selected_task == task_id
        fresh_calls.append(fresh)
        return copy.deepcopy(official)
    monkeypatch.setattr(shared_runtime, 'source_identity', source)
    def git(command, **kwargs):
        if command[3] == 'status':
            return ''
        directory = Path(command[2]).name
        return next(record['revision'] for record in task['sources'].values() if record['directory'] == directory)
    monkeypatch.setattr(source_repositories.subprocess, 'check_output', git)
    recipe = dict(id=f'robocasa.{task_id}.mimicgen.v1', provider=task['provider_id'],
        benchmark_id='robocasa', task_id=task_id, robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    execution = dict(runtime_root=str(tmp_path), versions={'numpy': 'fixed'},
        **runtime.execution_binding(tmp_path, task_id))
    monkeypatch.setattr(shared_runtime.importlib.metadata, 'version', lambda name: 'fixed')
    monkeypatch.setattr(shared_runtime.importlib, 'import_module', lambda name: SimpleNamespace(
        __file__=str(Path(execution['mimicgen_runtime']['sources'][name]['path']) / name / '__init__.py')))
    monkeypatch.setattr(shared_runtime.sys, 'path', list(shared_runtime.sys.path))
    for key in ('MUJOCO_GL', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR'):
        monkeypatch.setenv(key, str(tmp_path / key))
    return SimpleNamespace(spec={'recipe': recipe, 'execution': execution}, root=tmp_path,
        raw=raw, prepared=prepared, provenance=provenance_path, template=template,
        config=config, task_id=task_id, fresh_calls=fresh_calls)


def test_execution_rechecks_task_source_and_pinned_import_paths(bound_input, monkeypatch):
    configured = []
    monkeypatch.setattr(runtime.software_egl, 'configure', configured.append)
    native_import = runtime.importlib.import_module
    def import_official(name):
        assert configured == [bound_input.spec['execution']['software_renderer']]
        return native_import(name)
    monkeypatch.setattr(runtime.importlib, 'import_module', import_official)
    binding = runtime.verify_execution(bound_input.spec)
    assert binding['mimicgen_prepared']['source_input_sha256'] == file_hash(bound_input.raw)
    assert binding['mimicgen_runtime']['task_id'] == bound_input.task_id
    assert bound_input.fresh_calls == [False, True]


@pytest.mark.parametrize('changed', ['raw', 'prepared', 'template', 'provenance', 'package', 'import',
                                    'task', 'recipe_id', 'robot', 'null_prepared'])
def test_execution_rejects_changed_source_or_runtime(bound_input, monkeypatch, changed):
    f = bound_input
    if changed in ('raw', 'prepared', 'template', 'provenance'):
        getattr(f, changed).write_bytes(b'changed')
    elif changed == 'package':
        monkeypatch.setattr(runtime.importlib.metadata, 'version', lambda name: 'different')
    elif changed == 'import':
        monkeypatch.setattr(runtime.importlib, 'import_module', lambda name: SimpleNamespace(__file__='/tmp/other/module.py'))
    elif changed == 'null_prepared':
        value = json.loads(f.config.read_text())
        value['runtime']['prepared']['sha256'] = None
        f.config.write_text(json.dumps(value))
    else:
        field = {'task': 'task_id', 'recipe_id': 'id', 'robot': 'robot_id'}[changed]
        f.spec['recipe'][field] = 'Different'
    with pytest.raises(ValueError):
        runtime.verify_execution(f.spec)


@pytest.mark.parametrize('changed', ['source_key', 'metadata', 'shape', 'dtype', 'interface', 'extra_demo', 'mask'])
def test_binding_rejects_wrong_provenance_or_annotations_even_before_plan(bound_input, changed):
    f = bound_input
    definition = json.loads(f.config.read_text())
    task = definition['runtime']
    if changed in ('source_key', 'metadata', 'shape', 'dtype'):
        provenance = json.loads(f.provenance.read_text())
        row = provenance['selected_episodes'][0]
        if changed == 'source_key':
            row['source_episode'] = 'episode_000010'
        elif changed == 'metadata':
            row['ep_meta_sha256'] = 'f' * 64
        elif changed == 'shape':
            row['states']['shape'][1] += 1
        else:
            row['actions']['dtype'] = '<f4'
        f.provenance.write_text(json.dumps(provenance))
        task['input_provenance_sha256'] = file_hash(f.provenance)
    else:
        with h5py.File(f.prepared, 'a') as out:
            if changed == 'interface':
                out['data/demo_0/datagen_info'].attrs['env_interface_name'] = 'MG_Other'
            elif changed == 'extra_demo':
                out.create_group('data/demo_10')
            else:
                out.create_group('mask')
        task['prepared']['sha256'] = file_hash(f.prepared)
    f.config.write_text(json.dumps(definition))
    with pytest.raises(ValueError):
        runtime.execution_binding(f.root, f.task_id)


def test_unprepared_binding_fails_before_source_or_asset_work(tmp_path, monkeypatch):
    definition = copy.deepcopy(runtime.load_task_definition('CloseFridgeDrawer'))
    definition['runtime']['input_sha256'] = None
    monkeypatch.setattr(runtime, 'load_task_definition', lambda _: definition)
    monkeypatch.setattr(runtime, 'source_identity', lambda *a, **kw: pytest.fail('Unready input must fail first'))
    with pytest.raises(ValueError, match='not ready'):
        runtime.execution_binding(tmp_path, 'CloseFridgeDrawer')


@pytest.mark.parametrize('changed', ['provider_id', 'recipe_id', 'official_task_name'])
def test_registration_must_bind_exact_local_task(tmp_path, monkeypatch, changed):
    value = copy.deepcopy(runtime.load_task_definition('CloseFridgeDrawer'))
    if changed == 'official_task_name':
        value[changed] = 'Other'
    else:
        value['runtime'][changed] = ('robocasa_mimicgen_open_fridge_drawer'
                                    if changed == 'provider_id' else 'other')
    monkeypatch.setattr(runtime, 'load_task_definition', lambda _: value)
    with pytest.raises(ValueError):
        runtime.task_binding('CloseFridgeDrawer')


@pytest.mark.parametrize('task_id', ['TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnBlender', 'StartCoffeeMachine'])
def test_power_task_keeps_its_single_terminal_button_stage(task_id):
    stages = runtime.load_task_definition(task_id)['runtime']['official_subtasks']
    assert len(stages) == 1
    assert stages[0]['effective'] == dict(
        object_ref='button', subtask_term_signal=None, subtask_term_offset_range=[0, 0],
        selection_strategy='nearest_neighbor_interpolation', selection_strategy_kwargs={'nn_k': 5},
        action_noise=0.05, num_interpolation_steps=5, num_fixed_steps=0,
        apply_noise_during_interpolation=False, pad_zero=None)


def test_published_pick_place_recipes_bind_the_official_pnp_interfaces():
    from local_platform.generation.catalog import MIMICGEN_TASK_BINDINGS

    tasks = [task for task, _, _ in MIMICGEN_TASK_BINDINGS if task.startswith('PickPlace')]
    assert len(set(tasks)) == len(tasks) == 17
    for task in tasks:
        definition, binding = runtime.task_binding(task)
        alias = 'PnP' + task.removeprefix('PickPlace')
        assert definition['source']['task_id'] == task
        assert binding['template'].endswith('/kitchen_pnp/' + alias + '.json')
        assert binding['prepared']['interface_name'] == runtime.official_interface_name(task) == 'MG_' + alias
        assert [s['effective']['subtask_term_signal'] for s in binding['official_subtasks']] == [
            'stage_contact_obj', None]
