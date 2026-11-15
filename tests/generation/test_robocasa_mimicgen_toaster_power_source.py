"""Exact-source toaster conversion; no simulator or fixture lifecycle is run."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_toaster_power_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source


@pytest.fixture
def toaster_source(tmp_path, monkeypatch):
    f = make_task_source(tmp_path, monkeypatch, 'TurnOnToaster')
    resource = str(f['asset'])
    originals = {}
    for index, episode in enumerate(f['episodes']):
        directory = f['data']/'extras'/episode['key']
        obj = dict(name='obj', obj_groups='sandwich_bread', rotate_upright=True,
                   object_scale=0.85, type='object', info=dict(mjcf_path=resource),
                   placement=dict(fixture=f'toaster_{index}_group', rotation=[0, 0]),
                   reset_region=dict(name=('slotL', 'slotR', 'sideL_slotL', 'sideR_slotR')[index % 4],
                                     offset=[0.025, -0.02, 0.03], size=[0.035, 0.17], height=0.174))
        metadata = dict(object_cfgs=[obj], fixture_refs={}, note='original 官方 metadata')
        path = directory/'ep_meta.json'
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh name="toaster" file="{resource}"/></asset><worldbody/></mujoco>'.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
        originals[episode['key']] = metadata
    f['originals'] = originals
    f['reseal']()
    return f


def test_complete_pool_and_first_ten_preserve_bread_placement_and_raw_metadata(toaster_source):
    f = toaster_source
    index = source.build_index(f['data'], f['root'], f['binding'])
    assert index == f['reseal']() and len(index['episodes']) == 11
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == base.source_identity(f['task'], f['root'], fresh=True)
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    assert result['original_published_hdf5'] is False and result['total_samples'] == 20
    assert result['platform_conversion']['module_path'] == 'local_platform/generation/robocasa_mimicgen_toaster_power_source.py'
    assert result['platform_conversion']['module_sha256'] == file_hash(Path(source.__file__))
    assert result['platform_conversion']['base_module_sha256'] == file_hash(Path(base.__file__))
    assert file_hash(result['hdf5_path']) == result['sha256']
    with h5py.File(result['hdf5_path']) as h:
        assert set(h) == {'data'} and set(h['data']) == {f'demo_{i}' for i in range(10)}
        assert 'gripper_types' not in json.loads(h['data'].attrs['env_args'])['env_kwargs']
        for i, row in enumerate(result['selected_episodes']):
            key = f'episode_{i:06d}'
            demo = h[f'data/demo_{i}']
            assert set(demo) == {'states', 'actions'}
            assert demo['states'].dtype == demo['actions'].dtype == np.dtype('float64')
            assert demo['states'][()].tobytes() == f['states'][key].tobytes()
            assert demo['actions'][()].tobytes() == f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]].tobytes()
            raw = demo.attrs['ep_meta'].encode()
            assert raw == before[f['data']/f'extras/{key}/ep_meta.json']
            metadata = json.loads(raw)
            assert metadata == f['originals'][key]
            assert metadata['fixture_refs'] == {} and 'task_refs' not in metadata and 'refs' not in metadata
            assert row['ep_meta_sha256'] == hashlib.sha256(raw).hexdigest() == index['episodes'][i]['metadata_sha256']
            model = demo.attrs['model_file'].encode()
            assert model == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p, value in before.items())


@pytest.mark.parametrize('field,value', [
    ('fixture_refs', None), ('fixture_refs', []), ('fixture_refs', {'toaster': 'invented'}),
    ('object_cfgs', None), ('object_cfgs', []), ('object_cfgs', [{}, {}]),
    ('object_cfgs', [{}]), ('object_cfgs', [{'info': None}]),
    ('object_cfgs', [{'info': {'mjcf_path': ''}}]),
    ('object_cfgs', [{'info': {'mjcf_path': 123}}]),
    ('task_refs', None), ('task_refs', {}), ('refs', None), ('refs', {}),
])
def test_missing_or_invented_metadata_fails_before_output(toaster_source, field, value):
    f = toaster_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    metadata = read_json(path); metadata[field] = value
    atomic_json(path, metadata)
    episode.update(fixture_refs=metadata.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='Official TurnOnToaster'):
        source.build_index(f['data'], f['root'], f['binding'])
    destination = f['root']/'invalid-input'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists() and not list(f['root'].glob('.preparing-mimicgen-task-*'))


@pytest.mark.parametrize('field,value', [
    ('name', 'other'), ('obj_groups', 'other'), ('placement', None),
    ('placement', {}), ('placement', {'fixture': ''}),
    ('reset_region', None), ('reset_region', {}), ('reset_region', {'name': ''}),
])
def test_original_bread_and_placement_contract_is_checked_across_complete_pool(toaster_source, field, value):
    f = toaster_source
    episode = f['episodes'][-1]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    metadata = read_json(path); metadata['object_cfgs'][0][field] = value
    atomic_json(path, metadata); episode['metadata_sha256'] = file_hash(path); f['reseal']()
    with pytest.raises(ValueError, match='original bread object, placement and reset region'):
        source.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('reference', ['xml', 'object'])
def test_every_xml_and_object_resource_requires_frozen_subset(toaster_source, reference):
    f = toaster_source
    episode = f['episodes'][-1]; directory = f['data']/'extras'/episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory/'ep_meta.json'); metadata['object_cfgs'][0]['info']['mjcf_path'] = missing
        atomic_json(directory/'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory/'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_original_generic_and_sink_converters_remain_outside_toaster_contract(toaster_source):
    from local_platform.generation import robocasa_mimicgen_sink_spout_source as spout
    from local_platform.generation import robocasa_mimicgen_sink_source as faucet
    f = toaster_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    for converter in (spout, faucet):
        with pytest.raises(ValueError, match='frozen'):
            converter.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('task', ['TurnSinkSpout', 'TurnOnSinkFaucet', 'AdjustWaterTemperature',
                                'TurnOnToasterOven', '../TurnOnToaster', None, []])
def test_converter_only_accepts_exact_frozen_toaster_task(tmp_path, task):
    with pytest.raises(ValueError, match='frozen TurnOnToaster task'):
        source.prepare_input(tmp_path, task_id=task)
    with pytest.raises(ValueError, match='frozen TurnOnToaster task'):
        source.build_index(tmp_path, tmp_path, {'task_id': task})


def test_source_version_and_payload_task_cannot_be_substituted(toaster_source):
    f = toaster_source
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    path = f['data']/'extras/dataset_meta.json'; metadata = read_json(path); metadata['env'] = 'TurnOnToasterOven'
    atomic_json(path, metadata)
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='frozen TurnOnToaster task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_toaster_registration_binds_its_converter():
    path = 'local_platform/generation/robocasa_mimicgen_toaster_power_source.py'
    assert path in registration('robocasa_mimicgen_turn_on_toaster')['sources']
    owners = {read_json(p)['id'] for p in (Path(source.__file__).parent/'providers').glob('*.json')
              if path in read_json(p)['sources']}
    assert owners == {'robocasa_mimicgen_turn_on_toaster'}
