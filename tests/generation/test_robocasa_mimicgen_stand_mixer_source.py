"""The isolated converter preserves official empty metadata without weakening base."""
import gzip
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_stand_mixer_source as source
from local_platform.generation import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.generation.provider_registry import registration
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import MODALITY, make_task_source
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


@pytest.fixture(params=['OpenStandMixerHead', 'CloseStandMixerHead'])
def mixer_source(tmp_path, monkeypatch, request):
    f = make_task_source(tmp_path, monkeypatch, request.param)
    for episode in f['episodes']:
        path = f['data']/'extras'/episode['key']/'ep_meta.json'
        # Noncanonical whitespace and UTF-8 must also survive the HDF5 transfer.
        metadata = dict(object_cfgs=[], fixture_refs={}, note='original 官方 metadata')
        path.write_bytes(json.dumps(metadata, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode()+b'\r\n')
        episode.update(fixture_refs={}, metadata_sha256=file_hash(path))
    f['reseal']()
    return f


def test_complete_index_and_first_ten_preserve_empty_metadata_and_bytes(mixer_source):
    f = mixer_source
    index = source.build_index(f['data'], f['root'], f['binding'])
    assert index == f['reseal']()
    assert all(row['fixture_refs'] == {} for row in index['episodes'])
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == base.source_identity(f['task'], f['root'], fresh=True)
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    assert result['original_published_hdf5'] is False
    assert result['total_samples'] == 20
    assert file_hash(result['hdf5_path']) == result['sha256']
    converter = result['platform_conversion']
    assert converter['module_path'] == 'local_platform/generation/robocasa_mimicgen_stand_mixer_source.py'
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
            assert json.loads(ep_bytes)['object_cfgs'] == []
            assert row['ep_meta_sha256'] == indexed[ep_name]['sha256'] == index['episodes'][i]['metadata_sha256']
            model_bytes = demo.attrs['model_file'].encode()
            assert model_bytes == gzip.decompress(before[f['data']/f'extras/{key}/model.xml.gz'])
            assert row['model_sha256'] == hashlib.sha256(model_bytes).hexdigest()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p,value in before.items())


@pytest.mark.parametrize('bad', [
    {'object_cfgs': []}, {'fixture_refs': {}}, {'fixture_refs': {}, 'object_cfgs': None},
    {'fixture_refs': {}, 'object_cfgs': [{'name': 'invented'}]},
    {'fixture_refs': None, 'object_cfgs': []},
    {'fixture_refs': [], 'object_cfgs': []},
    {'fixture_refs': 'stand_mixer', 'object_cfgs': []},
    {'fixture_refs': {'stand_mixer': 'invented'}, 'object_cfgs': []},
])
def test_missing_invalid_or_fabricated_metadata_is_rejected(mixer_source, bad):
    f = mixer_source
    episode = f['episodes'][0]
    path = f['data']/'extras'/episode['key']/'ep_meta.json'
    atomic_json(path, bad)
    episode.update(fixture_refs=bad.get('fixture_refs'), metadata_sha256=file_hash(path))
    f['reseal']()
    with pytest.raises(ValueError, match='empty fixture_refs and object_cfgs'):
        source.build_index(f['data'], f['root'], f['binding'])
    destination = f['root']/'invalid-input'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


def test_original_converter_still_rejects_empty_refs(mixer_source):
    f = mixer_source
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='fixture references'):
        base._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)
    with pytest.raises(ValueError, match='fixture references'):
        base.build_index(f['data'], f['root'], f['binding'])


@pytest.mark.parametrize('task', ['OpenMicrowave', '../OpenStandMixerHead', None, []])
def test_converter_is_limited_to_the_frozen_task_pair(tmp_path, task):
    with pytest.raises(ValueError, match='frozen StandMixerHead task'):
        source.prepare_input(tmp_path, task_id=task)
    with pytest.raises(ValueError, match='frozen StandMixerHead task'):
        source.build_index(tmp_path, tmp_path, {'task_id': task})


def test_payload_task_and_frozen_source_id_cannot_be_substituted(mixer_source):
    f = mixer_source
    with pytest.raises(ValueError, match='frozen source ID'):
        source.build_index(f['data'], f['root'], dict(f['binding'], id='other-source'))
    path = f['data']/'extras/dataset_meta.json'
    metadata = read_json(path)
    metadata['env'] = 'OpenMicrowave'
    atomic_json(path, metadata)
    mapping, forward, _ = base._official_forward(f['root'])
    with pytest.raises(ValueError, match='frozen StandMixerHead task'):
        source._payload(f['data'], f['episodes'][0], MODALITY, mapping, forward)


def test_complete_pool_and_conversion_retain_array_validation(mixer_source):
    f = mixer_source
    f['arrays']['episode_000010'] = np.zeros((2, 12), dtype=np.float32)
    with pytest.raises(ValueError, match='float64'):
        source.build_index(f['data'], f['root'], f['binding'])
    f['arrays']['episode_000000'] = np.zeros((2, 12), dtype=np.float32)
    with pytest.raises(ValueError, match='float64'):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=f['root']/'bad-array')
    assert not (f['root']/'bad-array').exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


@pytest.mark.parametrize('provider', ['robocasa_mimicgen_open_stand_mixer_head',
                                      'robocasa_mimicgen_close_stand_mixer_head'])
def test_only_stand_mixer_registrations_bind_the_isolated_converter(provider):
    path = 'local_platform/generation/robocasa_mimicgen_stand_mixer_source.py'
    assert path in registration(provider)['sources']
    directory = Path(source.__file__).parent/'providers'
    owners = {read_json(p)['id'] for p in directory.glob('*.json') if path in read_json(p)['sources']}
    assert owners == {'robocasa_mimicgen_open_stand_mixer_head', 'robocasa_mimicgen_close_stand_mixer_head'}


# Frozen before G2.8: the isolated offline converter must not change old gates.
@pytest.mark.parametrize('provider,expected', [
    ('libero_registry_source_replay', 'ab0cbb57dec92771c46f7defdb078bf6f158ae112ab3d5fa750bc173d7051bd8'),
    ('libero_source_replay', 'aab3532f8bbd80aae8da3bafa24ab3ffa572858bc57f142e63d88f9979c86e63'),
    ('libero_suite_source_replay', 'f0124292fb064513b17f99bf31df424e9ad5a27d194d781a775c264f9475f932'),
    ('maniskill_motionplanning', '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0'),
    ('maniskill_native_augmentation', '3bd3d87dfd6f02165771502b504df0aab0ee330f24c66482b3418822e853bd51'),
    ('maniskill_native_port_isaacsim', '4988dfd8780cb1d941a05a66166eb4765e6605b8d13030f5b27d1ac75da3b775'),
    ('maniskill_native_port_mujoco', 'ba30b09db045efddb035246b5f9a80a647ec42058eb6e73c44bee0eb10463062'),
    ('maniskill_so100_motionplanning', 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24'),
    ('maniskill_source_replay', '91fd9ece53747b6c3aea2bac3aa6c38ec522ee5f920662f282ac908cab87d815'),
    ('maniskill_ycb_geometry', '5f9afd064983bf5e45996bab4e624f389ef1967eda902f82dba8fbf927bf480d'),
    ('portable_isaacsim', '11550d633da09d656b00cd00b7cba13f4aff0e80582de23703872091c057ffa6'),
    ('portable_mujoco', '50664bc96870caacb912d10695cc6f2095731bb8d4f50cc26901cabe64077a91'),
    ('robocasa_mimicgen', '4d252267e911ee91bf913b1cc19f013591fa1e737cfd928e8d38778c33904554'),
    ('robocasa_mimicgen_close_dishwasher', 'fd14471d48c0717e5b9486ed92e24f52e0c1dbcf8ea467bedcfccdc123a15352'),
    ('robocasa_mimicgen_close_fridge_drawer', 'e8fd97e1e233acaa08704e4c7bab9ad9db5320906b20a4429be971821a2bd846'),
    ('robocasa_mimicgen_close_microwave', '22b224eff236b1e79d5e043ff61d2f984781e2d3a108b58ad48d914413fd4f04'),
    ('robocasa_mimicgen_close_oven', 'd63a8b6b63a73f19c277bc5417b4802bc5efb6c70ad9438ec7f5495ea2ccea7d'),
    ('robocasa_mimicgen_close_toaster_oven_door', '44c34a516a34b16542a9aec7dcf723cb09f2d929147675accf4e8f5a8e297832'),
    ('robocasa_mimicgen_drawers', '14db0cc13de63df57628f650420b214ba009adbba873074c127cbcd06a5b93fa'),
    ('robocasa_mimicgen_open_dishwasher', '4943d4b5926223a449477ac992e82b4d79627e3a007b18452d04e4b9109ac444'),
    ('robocasa_mimicgen_open_fridge_drawer', 'ce3324f80d795f02deeecb1ded269a62f849f76e2157e79bad8d88d249821801'),
    ('robocasa_mimicgen_open_microwave', '9fe188bedb3249cf9a48f2abc7daa434f86879a570bb1456bf3d4c6e0db0a18b'),
    ('robocasa_mimicgen_open_oven', 'b26d378edbcbf7722aadd96db48bb986219ce618eac3f666c5ebb5530caa20a0'),
    ('robocasa_mimicgen_open_toaster_oven_door', 'a6f603de6f3ad67d0da352f3a95242bb01343c46cbb634ea35588b582e8d761f'),
    ('robocasa_mimicgen_slide_dishwasher_rack', 'a514325b1464609408ea52ca4957c3a85974587292e6c0af86c83d4b71f791f7'),
    ('robocasa_mimicgen_slide_oven_rack', 'c632c29f24607ab81fec6958e2a7159f9c0d9d123167f5af87b6b51ab89da634'),
    ('robocasa_mimicgen_slide_toaster_oven_rack', 'f3b396ec3c6bd37223a67f8997b13b49a570730f0b9b389ca80af10f04d5a618'),
    ('robocasa_registry_source_replay', 'fb74a6f93a27102ad926d604de6ba9a8217dd6d9b04a80adef6394be492e3467'),
    ('robocasa_source_replay', 'c080fcc068477cb75032dc2bef375a9d3af01f93855c6449ac2a9d4fceb7b1c7'),
    ('robotwin_adjust_bottle_expert', '0f2a7a200a2b2a1baa45c59ccb618446833661fd7e0489f41454899186041549'),
    ('robotwin_expert', '1958ea5a7bb4f8e97efee374726385cf5c922cbe00657048fcb8e7f08259472c'),
    ('robotwin_native_augmentation', '42cb20a406749aaec6055ed32b9baf47aee5b29cb32a5184f45cf0773efa83ca'),
    ('robotwin_native_port_isaacsim', 'e84d3d7a2cad723d85ff81386c05b9a112fc6149e69038e1c6810a9a78cfdb3b'),
    ('robotwin_native_port_mujoco', '6a5a46b731ce1ed8c285ccd43406b126c521c17cdde6fa582b363769d1c3afa9'),
    ('robotwin_semantic_roles_expert', '29b1caafb9ad847a3ae41dc50f000b669f41ee1a3e6d97a9342222a00f4e8751'),
])
def test_all_35_historical_provider_identities_are_retired_after_layout_migration(provider, expected):
    assert retired_provider_identity(provider) == expected
