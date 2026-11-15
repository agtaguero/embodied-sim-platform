"""Keep each stove episode's target and cookware references without inference."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_stove_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source


@pytest.fixture
def stove_source(tmp_path, monkeypatch, request):
    f = make_task_source(tmp_path, monkeypatch, getattr(request, 'param', 'TurnOnStove'))
    locations = ['rear_left', 'front_right', 'front_left', 'center', 'rear_center', 'rear_right', 'front_center']
    for i, episode in enumerate(f['episodes']):
        knob, burner = locations[i % len(locations)], locations[(i+1) % len(locations)]
        objects = [dict(name='cookware', info=dict(mjcf_path=str(f['asset'])), placement=dict(
            fixture='stove_main', sample_region_kwargs=dict(locs=[burner]), size=[0.02, 0.02]))]
        # Do not turn an observed object count into a converter restriction.
        if i == 1:
            objects.append(dict(name='another_object', info=dict(mjcf_path=str(f['asset']))))
        metadata = dict(fixture_refs={}, object_cfgs=objects,
            task_refs=dict(knob=knob, cookware_burner=burner, retained_note='原始字段'))
        directory = f['data']/'extras'/episode['key']
        path = directory/'ep_meta.json'
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{f["asset"]}"/></asset></mujoco>'.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    f['reseal']()
    return f


@pytest.mark.parametrize('stove_source', ['TurnOnStove', 'TurnOffStove'], indirect=True)
def test_complete_pool_and_first_ten_keep_task_refs_and_exact_bytes(stove_source):
    f = stove_source
    index = source.build_index(f['data'], f['root'], f['binding'])
    assert index == f['reseal']() and len(index['episodes']) == 11
    assert all(row['fixture_refs'] == {} for row in index['episodes'])
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == base.source_identity(f['task'], f['root'], fresh=True)
    assert result['total_samples'] == 20 and file_hash(result['hdf5_path']) == result['sha256']
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    conversion = result['platform_conversion']
    for name, module in [('module', source), ('base_module', base)]:
        assert conversion[name+'_path'] == 'local_platform/generation/'+Path(module.__file__).name
        assert conversion[name+'_sha256'] == file_hash(Path(module.__file__))
    indexed = {row['path']: row for row in index['files']}
    with h5py.File(result['hdf5_path']) as h:
        assert set(h['data']) == {f'demo_{i}' for i in range(10)}
        env = json.loads(h['data'].attrs['env_args'])
        assert env == result['original_dataset_metadata']['env_args']
        assert 'knob_id' not in env['env_kwargs'] and 'gripper_types' not in env['env_kwargs']
        for i, row in enumerate(result['selected_episodes']):
            key, demo = f'episode_{i:06d}', h[f'data/demo_{i}']
            assert set(demo) == {'states', 'actions'}
            assert demo['states'][()].tobytes() == f['states'][key].tobytes()
            assert demo['actions'][()].tobytes() == f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]].tobytes()
            assert demo['states'].dtype == demo['actions'].dtype == np.dtype('float64')
            assert row['states'] == base._array_record(demo['states'][()])
            assert row['actions'] == base._array_record(demo['actions'][()])
            assert row['retained_lerobot_actions'] == base._array_record(f['arrays'][key])
            ep_name, ep_bytes = f'extras/{key}/ep_meta.json', demo.attrs['ep_meta'].encode()
            assert ep_bytes == before[f['data']/ep_name]
            refs = json.loads(ep_bytes)['task_refs']
            assert refs['knob'] != refs['cookware_burner'] and refs['retained_note'] == '原始字段'
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model = demo.attrs['model_file'].encode()
            assert model == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p, value in before.items())


@pytest.mark.parametrize('field,value', [
    ('fixture_refs', None), ('fixture_refs', {'stove': 'invented'}),
    ('object_cfgs', []), ('object_cfgs', [{'info': {'mjcf_path': ''}}]),
    ('task_refs', None), ('task_refs', []), ('task_refs', {'knob': 'rear_left'}),
    ('task_refs', {'knob': '', 'cookware_burner': 'front_center'}),
    ('task_refs', {'knob': 'center', 'cookware_burner': 1}),
])
def test_missing_or_invalid_episode_contract_is_rejected(stove_source, field, value):
    f = stove_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    metadata = read_json(path)
    if value is None:
        metadata.pop(field)
    else:
        metadata[field] = value
    atomic_json(path, metadata)
    episode.update(fixture_refs=metadata.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='knob/cookware task_refs'):
        source.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('reference', ['xml', 'object'])
def test_all_pool_resources_require_the_frozen_subset(stove_source, reference):
    f = stove_source
    episode = f['episodes'][-1]  # Whole-pool checking includes episodes beyond first10.
    directory = f['data']/'extras'/episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory/'ep_meta.json')
        metadata['object_cfgs'][0]['info']['mjcf_path'] = missing
        atomic_json(directory/'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory/'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_old_source_and_task_boundaries_stay_strict(stove_source):
    f = stove_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    for task in ['LowerHeat', 'TurnOnMicrowave', None]:
        with pytest.raises(ValueError, match='frozen Stove power task'):
            source.prepare_input(f['root'], task_id=task)
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'LowerHeat'
    atomic_json(path, metadata)
    with pytest.raises(ValueError, match='frozen Stove power task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_stove_power_registrations_bind_the_isolated_converter():
    path = 'local_platform/generation/robocasa_mimicgen_stove_source.py'
    providers = {'robocasa_mimicgen_turn_on_stove', 'robocasa_mimicgen_turn_off_stove'}
    assert all(path in registration(provider)['sources'] for provider in providers)
    directory = Path(source.__file__).parent/'providers'
    assert {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']} == providers
