"""Coffee conversion retains object resources, original metadata and model bytes."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_coffee_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source

TASKS = ['CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine']


@pytest.fixture
def coffee_source(tmp_path, monkeypatch, request):
    f = make_task_source(tmp_path, monkeypatch, getattr(request, 'param', TASKS[0]))
    resource = str(f['asset'])
    model = (f'<mujoco><asset><mesh name="mug_mesh" file="{resource}"/></asset>'
        '<worldbody><body name="coffee_machine_main">'
        '<site name="coffee_machine_main_receptacle_place_site"/>'
        '<geom name="coffee_machine_main_start_button_left"/>'
        '<geom name="coffee_machine_main_start_button_right"/></body>'
        '<body name="obj_main"><joint type="free"/>'
        '<geom mesh="mug_mesh"/></body></worldbody></mujoco>')
    for i, episode in enumerate(f['episodes']):
        # Synthetic variation prevents an observed object count/name becoming a rule.
        objects = [dict(name='obj', obj_groups='mug', info=dict(mjcf_path=resource),
            placement=dict(fixture='coffee_machine_main', ensure_valid_placement=False,
                           rotation=[0.1, 0.2]), reset_region='original_region')]
        if i % 2 == 0:
            objects.append(dict(name='another_original_object', info=dict(mjcf_path=resource)))
        metadata = dict(fixture_refs={}, object_cfgs=objects, note='原始 mug / coffee 元数据')
        directory = f['data']/'extras'/episode['key']
        path = directory/'ep_meta.json'
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(model.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    f['reseal']()
    return f


@pytest.mark.parametrize('coffee_source', TASKS, indirect=True)
def test_complete_pool_and_first_ten_preserve_objects_model_and_bytes(coffee_source):
    f = coffee_source
    index = source.build_index(f['data'], f['root'], f['binding'])
    assert index == f['reseal']() and len(index['episodes']) == 11
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == base.source_identity(f['task'], f['root'], fresh=True)
    assert result['total_samples'] == 20 and file_hash(result['hdf5_path']) == result['sha256']
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    for name, module in [('module', source), ('base_module', base)]:
        assert result['platform_conversion'][name+'_path'] == 'local_platform/generation/'+Path(module.__file__).name
        assert result['platform_conversion'][name+'_sha256'] == file_hash(Path(module.__file__))
    indexed = {row['path']: row for row in index['files']}
    with h5py.File(result['hdf5_path']) as h:
        assert set(h['data']) == {f'demo_{i}' for i in range(10)}
        env = json.loads(h['data'].attrs['env_args'])
        assert env == result['original_dataset_metadata']['env_args']
        assert not {'enable_fixtures', 'update_fxtr_cfg_dict', 'gripper_types'} & env['env_kwargs'].keys()
        for i, row in enumerate(result['selected_episodes']):
            key, demo = f'episode_{i:06d}', h[f'data/demo_{i}']
            assert set(demo) == {'states', 'actions'}
            assert demo['states'][()].tobytes() == f['states'][key].tobytes()
            assert demo['actions'][()].tobytes() == f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]].tobytes()
            assert demo['states'].dtype == demo['actions'].dtype == np.dtype('float64')
            ep_name, ep_bytes = f'extras/{key}/ep_meta.json', demo.attrs['ep_meta'].encode()
            assert ep_bytes == before[f['data']/ep_name]
            metadata = json.loads(ep_bytes)
            assert metadata['fixture_refs'] == {} and len(metadata['object_cfgs']) == (2 if i % 2 == 0 else 1)
            assert 'task_refs' not in metadata and 'refs' not in metadata
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model = demo.attrs['model_file'].encode()
            assert model == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p, value in before.items())


@pytest.mark.parametrize('bad', [
    {'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {'coffee_machine': 'invented'}, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {}, 'object_cfgs': []},
    {'fixture_refs': {}, 'object_cfgs': [{'name': 'missing-resource'}]},
])
def test_missing_or_fabricated_source_contract_is_rejected(coffee_source, bad):
    f = coffee_source
    episode = f['episodes'][0]
    atomic_json(f['data']/'extras'/episode['key']/'ep_meta.json', bad)
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs with MJCF paths'):
        source._payload(f['data'], episode, MODALITY, mapping, forward)


@pytest.mark.parametrize('reference', ['xml', 'second_object'])
def test_last_pool_episode_resources_require_the_frozen_subset(coffee_source, reference):
    f = coffee_source
    episode = f['episodes'][-1]  # Outside first10; every object's resource must be checked.
    directory = f['data']/'extras'/episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory/'ep_meta.json')
        metadata['object_cfgs'][1]['info']['mjcf_path'] = missing
        atomic_json(directory/'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory/'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_exact_task_source_identity_and_old_generic_boundary(coffee_source):
    f = coffee_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id=source.SOURCE_IDS[TASKS[1]]))
    for task in ['TurnOnBlender', 'OpenCoffeeMachineLid', None]:
        with pytest.raises(ValueError, match='frozen Coffee tasks'):
            source.prepare_input(f['root'], task_id=task)
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'TurnOnBlender'
    atomic_json(path, metadata)
    with pytest.raises(ValueError, match='frozen Coffee tasks'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_coffee_providers_bind_the_converter():
    path = 'local_platform/generation/robocasa_mimicgen_coffee_source.py'
    providers = {'robocasa_mimicgen_coffee_serve_mug', 'robocasa_mimicgen_coffee_setup_mug',
                 'robocasa_mimicgen_start_coffee_machine'}
    assert all(path in registration(provider)['sources'] for provider in providers)
    directory = Path(source.__file__).parent/'providers'
    assert {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']} == providers
