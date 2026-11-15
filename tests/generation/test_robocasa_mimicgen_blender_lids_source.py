"""Preserve the auxiliary lid model and original empty Blender metadata."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_blender_lids_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source


@pytest.fixture
def blender_source(tmp_path, monkeypatch, request):
    f = make_task_source(tmp_path, monkeypatch, getattr(request, 'param', 'OpenBlenderLid'))
    # A tiny synthetic model tests preservation, not native fixture construction.
    model = (f'<mujoco><asset><mesh name="lid_mesh" file="{f["asset"]}"/></asset>'
        '<worldbody><body name="blender_lid_main"><joint type="free" damping="0.0005"/>'
        '<geom name="blender_lid_handle_main" mesh="lid_mesh"/></body>'
        '<body name="blender_main"><geom name="blender_reg_main"/></body></worldbody></mujoco>')
    for episode in f['episodes']:
        directory = f['data']/'extras'/episode['key']
        path = directory/'ep_meta.json'
        metadata = dict(fixture_refs={}, object_cfgs=[], note='原始辅助盖体 metadata')
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        with gzip.open(directory/'model.xml.gz', 'wb') as stream:
            stream.write(model.encode())
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    f['reseal']()
    return f


@pytest.mark.parametrize('blender_source', ['OpenBlenderLid', 'CloseBlenderLid'], indirect=True)
def test_complete_pool_and_first_ten_preserve_empty_metadata_and_auxiliary_model(blender_source):
    f = blender_source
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
        assert 'enable_fixtures' not in env['env_kwargs'] and 'gripper_types' not in env['env_kwargs']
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
            meta = json.loads(ep_bytes)
            assert meta['fixture_refs'] == {} and meta['object_cfgs'] == []
            assert 'task_refs' not in meta and 'refs' not in meta
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model = demo.attrs['model_file'].encode()
            assert model == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p, value in before.items())


@pytest.mark.parametrize('bad', [
    {'object_cfgs': []}, {'fixture_refs': {}},
    {'fixture_refs': None, 'object_cfgs': []}, {'fixture_refs': [], 'object_cfgs': []},
    {'fixture_refs': {'blender': 'invented'}, 'object_cfgs': []},
    {'fixture_refs': {}, 'object_cfgs': None},
    {'fixture_refs': {}, 'object_cfgs': [{'name': 'invented_lid'}]},
])
def test_missing_or_fabricated_refs_and_objects_are_rejected(blender_source, bad):
    f = blender_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    atomic_json(path, bad)
    episode.update(fixture_refs=bad.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_last_episode_auxiliary_asset_must_belong_to_frozen_subset(blender_source):
    f = blender_source
    directory = f['data']/'extras'/f['episodes'][-1]['key']
    missing = str(f['asset'].with_name('unfrozen_lid.obj'))
    with gzip.open(directory/'model.xml.gz', 'wb') as stream:
        stream.write(f'<mujoco><asset><mesh file="{missing}"/></asset></mujoco>'.encode())
    f['reseal']()
    with pytest.raises(ValueError, match='outside the frozen bootstrap subset'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_old_source_and_task_boundaries_stay_strict(blender_source):
    f = blender_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    for task in ['TurnOnBlender', 'OpenStandMixerHead', None]:
        with pytest.raises(ValueError, match='frozen BlenderLid task'):
            source.prepare_input(f['root'], task_id=task)
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'TurnOnBlender'
    atomic_json(path, metadata)
    with pytest.raises(ValueError, match='frozen BlenderLid task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_only_blender_lid_registrations_bind_the_isolated_converter():
    path = 'local_platform/generation/robocasa_mimicgen_blender_lids_source.py'
    providers = {'robocasa_mimicgen_open_blender_lid', 'robocasa_mimicgen_close_blender_lid'}
    assert all(path in registration(provider)['sources'] for provider in providers)
    directory = Path(source.__file__).parent/'providers'
    assert {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']} == providers
