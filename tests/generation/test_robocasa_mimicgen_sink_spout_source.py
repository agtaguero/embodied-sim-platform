"""Lossless exact-source conversion; no native sink simulation is performed."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_sink_spout_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.generation.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source


@pytest.fixture
def sink_source(tmp_path, monkeypatch):
    f = make_task_source(tmp_path, monkeypatch, 'TurnSinkSpout')
    # The tiny frozen resource exercises reference membership, not native loading.
    resource = str(f['asset'])
    objects = [
        dict(name='distr_counter_0', info=dict(mjcf_path=resource),
             placement=dict(fixture='counter_main', pos=['ref', -1.0], offset=[0.0, 0.1])),
        dict(name='distr_sink', info=dict(mjcf_path=resource), washable=True,
             placement=dict(fixture='sink_main', size=[0.3, 0.4], pos=[None, -1.0])),
    ]
    f['objects'] = objects
    for index, episode in enumerate(f['episodes']):
        directory = f['data']/'extras'/episode['key']
        metadata = dict(object_cfgs=objects, fixture_refs={}, note='original 官方 metadata',
                        task_refs=dict(behavior='left' if index % 2 == 0 else 'right',
                                       init_sink_mode='on' if index % 3 == 0 else 'off'))
        path = directory/'ep_meta.json'
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh name="fixture" file="{resource}"/></asset><worldbody/></mujoco>'.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    f['reseal']()
    return f


def test_complete_pool_and_first_ten_preserve_objects_refs_and_bytes(sink_source):
    f = sink_source
    index = source.build_index(f['data'], f['root'], f['binding'])
    assert index == f['reseal']()
    assert len(index['episodes']) == 11
    assert all(row['fixture_refs'] == {} for row in index['episodes'])
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == base.source_identity(f['task'], f['root'], fresh=True)
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    assert result['original_published_hdf5'] is False
    assert result['total_samples'] == 20
    assert file_hash(result['hdf5_path']) == result['sha256']
    converter = result['platform_conversion']
    assert converter['module_path'] == 'local_platform/generation/robocasa_mimicgen_sink_spout_source.py'
    assert converter['module_sha256'] == file_hash(Path(source.__file__))
    assert converter['base_module_path'] == 'local_platform/generation/robocasa_mimicgen_tasks_source.py'
    assert converter['base_module_sha256'] == file_hash(Path(base.__file__))
    indexed = {row['path']: row for row in index['files']}
    with h5py.File(result['hdf5_path']) as h:
        assert set(h) == {'data'}
        assert set(h['data']) == {f'demo_{i}' for i in range(10)}
        assert json.loads(h['data'].attrs['env_args']) == result['original_dataset_metadata']['env_args']
        for i, row in enumerate(result['selected_episodes']):
            key = f'episode_{i:06d}'
            demo = h[f'data/demo_{i}']
            assert set(demo) == {'states', 'actions'}
            assert demo['states'][()].tobytes() == f['states'][key].tobytes()
            assert demo['actions'][()].tobytes() == f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]].tobytes()
            assert demo['states'].dtype == demo['actions'].dtype == np.dtype('float64')
            assert row['states'] == base._array_record(demo['states'][()])
            assert row['actions'] == base._array_record(demo['actions'][()])
            assert row['retained_lerobot_actions'] == base._array_record(f['arrays'][key])
            ep_name = f'extras/{key}/ep_meta.json'
            ep_bytes = demo.attrs['ep_meta'].encode()
            assert ep_bytes == before[f['data']/ep_name]
            assert json.loads(ep_bytes)['fixture_refs'] == {}
            assert json.loads(ep_bytes)['object_cfgs'] == f['objects']
            assert json.loads(ep_bytes)['task_refs'] == dict(
                behavior='left' if i % 2 == 0 else 'right',
                init_sink_mode='on' if i % 3 == 0 else 'off')
            assert 'initial_temp_state' not in json.loads(ep_bytes)
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model_bytes = demo.attrs['model_file'].encode()
            assert model_bytes == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model_bytes).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p,value in before.items())


@pytest.mark.parametrize('bad', [
    {'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {}}, {'fixture_refs': {}, 'object_cfgs': None},
    {'fixture_refs': {}, 'object_cfgs': []},
    {'fixture_refs': {}, 'object_cfgs': [{'name': 'missing-info'}]},
    {'fixture_refs': {}, 'object_cfgs': [{'info': None}]},
    {'fixture_refs': {}, 'object_cfgs': [{'info': {'mjcf_path': ''}}]},
    {'fixture_refs': {}, 'object_cfgs': [{'info': {'mjcf_path': 123}}]},
    {'fixture_refs': None, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': [], 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {'sink': 'invented'}, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
])
def test_missing_invalid_or_fabricated_metadata_is_rejected(sink_source, bad):
    f = sink_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    atomic_json(path, bad)
    episode.update(fixture_refs=bad.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs with MJCF paths'):
        source.build_index(f['data'], f['root'], f['binding'])
    destination = f['root']/'invalid-input'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


@pytest.mark.parametrize('reference', ['xml', 'first-object', 'last-object'])
def test_every_xml_and_object_resource_requires_the_frozen_subset(sink_source, reference):
    f = sink_source
    # Use the last episode to prove the full pool is audited, not just first ten.
    episode = f['episodes'][-1]
    directory = f['data']/'extras'/episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory/'ep_meta.json')
        metadata['object_cfgs'][0 if reference == 'first-object' else -1]['info']['mjcf_path'] = missing
        atomic_json(directory/'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory/'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_original_converter_still_rejects_empty_refs(sink_source):
    f = sink_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='fixture references'):
        base.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('task', ['TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', '../TurnSinkSpout', None, []])
def test_converter_is_limited_to_the_frozen_spout_task(tmp_path, task):
    with pytest.raises(ValueError, match='frozen TurnSinkSpout task'):
        source.prepare_input(tmp_path, task_id=task)
    with pytest.raises(ValueError, match='frozen TurnSinkSpout task'):
        source.build_index(tmp_path, tmp_path, {'task_id': task})


def test_payload_task_and_frozen_source_id_cannot_be_substituted(sink_source):
    f = sink_source
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'TurnOnElectricKettle'
    atomic_json(path, metadata)
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='frozen TurnSinkSpout task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_spout_registration_binds_the_isolated_converter():
    provider = 'robocasa_mimicgen_turn_sink_spout'
    path = 'local_platform/generation/robocasa_mimicgen_sink_spout_source.py'
    assert path in registration(provider)['sources']
    directory = Path(source.__file__).parent/'providers'
    owners = {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']}
    assert owners == {'robocasa_mimicgen_turn_sink_spout'}


@pytest.mark.parametrize('task_refs', [
    None, [], {}, {'behavior': 'left'}, {'init_sink_mode': 'on'},
    {'behavior': 'center', 'init_sink_mode': 'on'},
    {'behavior': 'left', 'init_sink_mode': 'invalid'},
    {'behavior': False, 'init_sink_mode': 'on'},
    {'behavior': 'right', 'init_sink_mode': True},
])
def test_original_direction_and_faucet_mode_cannot_be_missing_or_replaced(sink_source, task_refs):
    f = sink_source
    episode = f['episodes'][-1]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    metadata = read_json(path)
    metadata['task_refs'] = task_refs
    atomic_json(path, metadata)
    episode['metadata_sha256'] = file_hash(path)
    f['reseal']()
    with pytest.raises(ValueError, match='original task_refs direction and faucet mode'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_existing_faucet_converter_still_refuses_spout(sink_source):
    from local_platform.generation import robocasa_mimicgen_sink_source as faucet

    f = sink_source
    with pytest.raises(ValueError, match='frozen SinkFaucet task'):
        faucet.build_index(f['data'], f['root'], f['binding'])
    with pytest.raises(ValueError, match='frozen SinkFaucet task'):
        faucet.prepare_input(f['root'], task_id=f['task'])
