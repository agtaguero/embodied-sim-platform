"""Microwave power conversion preserves empty refs and optional containers."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_microwave_power_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source


@pytest.fixture
def microwave_source(tmp_path, monkeypatch, request):
    f = make_task_source(tmp_path, monkeypatch, getattr(request, 'param', 'TurnOnMicrowave'))
    resource = str(f['asset'])
    for i, episode in enumerate(f['episodes']):
        objects = [dict(name='obj', info=dict(mjcf_path=resource), placement=dict(
            size=[0.05, 0.05], ensure_object_boundary_in_range=False, sample_args={}))]
        if i % 2:
            objects.insert(0, dict(name='obj_container', info=dict(mjcf_path=resource),
                placement=dict(fixture='microwave_main', try_to_place_in='container')))
        directory = f['data']/'extras'/episode['key']
        metadata = dict(object_cfgs=objects, fixture_refs={}, note='original 官方 metadata')
        path = directory/'ep_meta.json'
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{resource}"/></asset></mujoco>'.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    # A nullable official setting is metadata, not a request to invent fixtures.
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env_args']['env_kwargs']['enable_fixtures'] = None
    atomic_json(path, metadata)
    f['reseal']()
    return f


@pytest.mark.parametrize('microwave_source', ['TurnOnMicrowave', 'TurnOffMicrowave'], indirect=True)
def test_complete_pool_and_first_ten_keep_optional_objects_and_exact_bytes(microwave_source):
    f = microwave_source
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
        assert env['env_kwargs']['enable_fixtures'] is None
        assert 'gripper_types' not in env['env_kwargs']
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
            assert len(json.loads(ep_bytes)['object_cfgs']) == 1+i % 2
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model = demo.attrs['model_file'].encode()
            assert model == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p, value in before.items())


@pytest.mark.parametrize('bad', [
    {'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': None, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': [], 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {'microwave': 'invented'}, 'object_cfgs': [{'info': {'mjcf_path': 'unused'}}]},
    {'fixture_refs': {}, 'object_cfgs': []},
    {'fixture_refs': {}, 'object_cfgs': [{'name': 'missing-info'}]},
    {'fixture_refs': {}, 'object_cfgs': [{'info': {'mjcf_path': ''}}]},
])
def test_invalid_or_fabricated_metadata_is_rejected(microwave_source, bad):
    f = microwave_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    atomic_json(path, bad)
    episode.update(fixture_refs=bad.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs with MJCF paths'):
        source.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('reference', ['xml', 'object'])
def test_all_pool_resources_require_the_frozen_subset(microwave_source, reference):
    f = microwave_source
    episode = f['episodes'][-1]  # Outside first10, with no optional container.
    directory = f['data']/'extras'/episode['key']
    missing = str(f['asset'].with_name('unfrozen.xml'))
    if reference == 'xml':
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    else:
        metadata = read_json(directory/'ep_meta.json')
        metadata['object_cfgs'][-1]['info']['mjcf_path'] = missing
        atomic_json(directory/'ep_meta.json', metadata)
        episode['metadata_sha256'] = file_hash(directory/'ep_meta.json')
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_old_source_and_task_boundaries_stay_strict(microwave_source):
    f = microwave_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    for task in ['OpenMicrowave', 'TurnOnSinkFaucet', None]:
        with pytest.raises(ValueError, match='frozen Microwave power task'):
            source.prepare_input(f['root'], task_id=task)
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'OpenMicrowave'
    atomic_json(path, metadata)
    with pytest.raises(ValueError, match='frozen Microwave power task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_microwave_power_registrations_bind_the_isolated_converter():
    path = 'local_platform/generation/robocasa_mimicgen_microwave_power_source.py'
    providers = {'robocasa_mimicgen_turn_on_microwave', 'robocasa_mimicgen_turn_off_microwave'}
    assert all(path in registration(provider)['sources'] for provider in providers)
    directory = Path(source.__file__).parent/'providers'
    assert {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']} == providers
