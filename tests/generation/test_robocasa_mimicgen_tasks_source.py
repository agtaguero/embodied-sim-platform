import copy
import gzip
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_tasks_source as source
from local_platform.data_assets.dataset import atomic_json
from local_platform.native.content import digest
from local_platform.generation.source_replay import file_hash

MAPPING = {'end_effector_position': (0, 3), 'end_effector_rotation': (3, 6),
           'gripper_close': (6, 7), 'base_motion': (7, 11), 'control_mode': (11, 12)}
MODALITY = {'action': {key: {'original_key': 'action', 'start': start, 'end': end}
                      for key, start, end in [('base_motion', 0, 4), ('control_mode', 4, 5),
                      ('end_effector_position', 5, 8), ('end_effector_rotation', 8, 11),
                      ('gripper_close', 11, 12)]}}


@pytest.fixture(params=['CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'PreheatOven', 'AdjustWaterTemperature'])
def task_source(tmp_path, monkeypatch, request):
    return make_task_source(tmp_path, monkeypatch, request.param)


def make_task_source(tmp_path, monkeypatch, task):
    config = copy.deepcopy(source.load_task_definition(task))
    binding = config['source']
    binding['episode_count'] = 11
    configs = tmp_path/'configs'
    (configs/'assets').mkdir(parents=True)
    monkeypatch.setattr(source, 'TASK_DIRECTORY', configs)
    directory = tmp_path/'.local-data/source-replay'/binding['id']
    data = directory/'data'
    (data/'extras').mkdir(parents=True)
    (data/'meta').mkdir()
    (data/'data/chunk-000').mkdir(parents=True)
    controller = dict(type='HYBRID_MOBILE_BASE', body_parts={'right': {
        'type': 'OSC_POSE', 'input_type': 'delta', 'input_ref_frame': 'base'}})
    binding['controller_sha256'] = digest(controller)
    metadata = dict(**binding['source_collection_versions'], total=22, env=task,
        env_args=dict(type=1, env_name=task, env_kwargs=dict(env_name=task, robots='PandaOmron',
            controller_configs=controller, obj_instance_split='pretrain', layout_ids=-2, style_ids=-2)))
    atomic_json(data/'extras/dataset_meta.json', metadata)
    atomic_json(data/'meta/modality.json', MODALITY)
    atomic_json(data/'meta/info.json', {'fps': 20})
    asset = tmp_path/'.runtimes/sources/robocasa-source/robocasa/models/assets/test.obj'
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b'source-test-resource')
    resource = dict(path=asset.relative_to(tmp_path).as_posix().replace('.runtimes/sources/', '.runtimes/'), size_bytes=asset.stat().st_size,
                    sha256=file_hash(asset))
    atomic_json(configs/binding['bootstrap_manifest'], dict(
        schema_version='robocasa-mimicgen-task-bootstrap.v1', task_id=task,
        source_archive_sha256=binding['sha256'], source_episode_count=11, resources=[resource]))
    binding['bootstrap_assets_sha256'] = file_hash(configs/binding['bootstrap_manifest'])
    arrays, states, episodes = {}, {}, []
    for i in range(11):
        key = f'episode_{i:06d}'
        ep = data/'extras'/key
        ep.mkdir()
        arrays[key] = np.arange(24, dtype=np.float64).reshape(2, 12)+.1234567891234567
        arrays[key][0, 0] = -0.0
        states[key] = np.arange(8, dtype=np.float64).reshape(2, 4)+.00000000000003
        np.savez_compressed(ep/'states.npz', states=states[key])
        with gzip.open(ep/'model.xml.gz', 'wb') as stream:
            stream.write(b'<mujoco><worldbody/></mujoco>')
        atomic_json(ep/'ep_meta.json', dict(object_cfgs=[], fixture_refs={'fixture': 'fixture_main'}))
        (data/'data/chunk-000'/f'{key}.parquet').write_bytes(b'fixed-parquet-fixture')
        episodes.append(dict(key=key, steps=2, state_width=4, fixture_refs={'fixture': 'fixture_main'},
                             metadata_sha256=file_hash(ep/'ep_meta.json')))

    def reseal():
        for name, field in [('extras/dataset_meta.json', 'dataset_meta_sha256'),
                            ('meta/info.json', 'info_sha256'), ('meta/modality.json', 'modality_sha256')]:
            binding[field] = file_hash(data/name)
        files = [dict(path=p.relative_to(data).as_posix(), size_bytes=p.stat().st_size,
                      sha256=file_hash(p)) for p in sorted(data.rglob('*')) if p.is_file()]
        index = dict(schema_version='robocasa-registry-index.v1', files=files, episodes=episodes,
                     bootstrap_assets_sha256=binding['bootstrap_assets_sha256'], assets=[resource])
        binding['source_index_sha256'] = digest(index)
        atomic_json(configs/(task+'.json'), config)
        atomic_json(directory/'manifest.json', dict(schema_version='robocasa-registry-source.v1',
                                                   source=binding, index=index))
        return index
    reseal()

    def forward(native, modality):
        raw = np.empty_like(native)
        for key, item in modality['action'].items():
            start, end = MAPPING[key]
            raw[:, item['start']:item['end']] = native[:, start:end]
        return raw
    monkeypatch.setattr(source, '_official_forward', lambda root: (MAPPING, forward, {'sha256': 'b'*64}))
    monkeypatch.setattr(source, '_read_actions', lambda path: arrays[Path(path).stem].copy())
    return dict(root=tmp_path, task=task, config=config, binding=binding, configs=configs, data=data,
                directory=directory, arrays=arrays, states=states, episodes=episodes, reseal=reseal, asset=asset)


def test_complete_index_and_selected_input_are_lossless(task_source):
    f = task_source
    assert source.build_index(f['data'], f['root'], f['binding']) == f['reseal']()
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['source_identity'] == source.source_identity(f['task'], f['root'], fresh=True)
    assert result['simulation_performed'] is result['datagen_info_present'] is False
    assert result['original_hdf5_masks_recoverable'] is False
    assert result['total_samples'] == 20
    assert file_hash(result['hdf5_path']) == result['sha256']
    with h5py.File(result['hdf5_path']) as h:
        assert set(h) == {'data'}
        assert set(h['data']) == {f'demo_{i}' for i in range(10)}
        assert 'gripper_types' not in json.loads(h['data'].attrs['env_args'])['env_kwargs']
        for i, row in enumerate(result['selected_episodes']):
            key = f'episode_{i:06d}'
            demo = h[f'data/demo_{i}']
            assert set(demo) == {'states', 'actions'}
            assert demo['states'][()].tobytes() == f['states'][key].tobytes()
            assert demo['actions'][()].tobytes() == f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]].tobytes()
            assert demo.attrs['ep_meta'] == (f['data']/'extras'/key/'ep_meta.json').read_text()
            assert row['official_forward_roundtrip_bitwise'] is True
    assert all(p.read_bytes() == value for p,value in before.items())
    with pytest.raises(FileExistsError):
        source.prepare_input(f['root'], task_id=f['task'])


def test_runtime_and_other_task_configuration_do_not_change_source_identity(task_source):
    f = task_source
    before = source.source_identity(f['task'], f['root'], fresh=True)
    f['config']['runtime'] = {'changed': 'runtime is independently bound by provider'}
    atomic_json(f['configs']/(f['task']+'.json'), f['config'])
    atomic_json(f['configs']/'UnrelatedTask.json', {'unrelated': True})
    assert source.source_identity(f['task'], f['root'], fresh=True) == before


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_temperature_input_preserves_original_initial_state_and_sink_reference(tmp_path, monkeypatch, newline):
    f = make_task_source(tmp_path, monkeypatch, 'AdjustWaterTemperature')
    originals = {}
    for index, episode in enumerate(f['episodes']):
        key = episode['key']
        path = f['data']/'extras'/key/'ep_meta.json'
        metadata = dict(object_cfgs=[], fixture_refs={'sink': f'sink_{index}_group'},
                        initial_temp_state='cold' if index % 2 == 0 else 'hot')
        atomic_json(path, metadata)
        path.write_bytes(path.read_bytes().replace(b'\n', newline.encode()))
        originals[key] = path.read_bytes()
        episode.update(fixture_refs=metadata['fixture_refs'], metadata_sha256=file_hash(path))
    f['reseal']()
    assert source.build_index(f['data'], f['root'], f['binding']) == f['reseal']()
    result = source.prepare_input(f['root'], task_id=f['task'])
    with h5py.File(result['hdf5_path']) as dataset:
        for index in range(10):
            raw = dataset[f'data/demo_{index}'].attrs['ep_meta'].encode()
            assert raw == originals[f'episode_{index:06d}']
            metadata = json.loads(raw)
            assert metadata['initial_temp_state'] == ('cold' if index % 2 == 0 else 'hot')
            assert metadata['fixture_refs'] == {'sink': f'sink_{index}_group'}
            assert metadata['object_cfgs'] == []
            assert 'task_refs' not in metadata and 'refs' not in metadata


@pytest.mark.parametrize('n', [0, 9, 11, True, 10.0])
def test_selection_cannot_drift(task_source, n):
    with pytest.raises(ValueError, match='first ten'):
        source.prepare_input(task_source['root'], task_id=task_source['task'], n=n)


@pytest.mark.parametrize('change', ['state_dtype', 'state_shape', 'state_nan', 'actions_dtype',
                                   'actions_nan', 'actions_shape', 'roundtrip', 'gripper_override'])
def test_invalid_payload_fails_and_cleans_staging(task_source, monkeypatch, change):
    f = task_source
    key = 'episode_000000'
    if change.startswith('state_'):
        value = f['states'][key].copy()
        if change == 'state_dtype': value = value.astype(np.float32)
        elif change == 'state_shape': value = value[:1]
        else: value[0, 0] = np.nan
        np.savez_compressed(f['data']/'extras'/key/'states.npz', states=value)
        f['reseal']()
    elif change.startswith('actions_'):
        value = f['arrays'][key].copy()
        if change == 'actions_dtype': value = value.astype(np.float32)
        elif change == 'actions_shape': value = value[:, :11]
        else: value[0, 0] = np.nan
        f['arrays'][key] = value
    elif change == 'gripper_override':
        path = f['data']/'extras/dataset_meta.json'
        meta = json.loads(path.read_text())
        meta['env_args']['env_kwargs']['gripper_types'] = 'PandaGripper'
        atomic_json(path, meta)
        f['reseal']()
    else:
        mapping, forward, helper = source._official_forward(f['root'])
        monkeypatch.setattr(source, '_official_forward', lambda root: (
            mapping, lambda x,m: forward(x,m).astype(np.float32), helper))
    destination = f['root']/'failed'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


def test_complete_index_checks_unselected_payload(task_source):
    f = task_source
    f['arrays']['episode_000010'] = np.zeros((2, 12), dtype=np.float32)
    with pytest.raises(ValueError, match='float64'):
        source.build_index(f['data'], f['root'], f['binding'])


def test_selected_verification_scope_and_tampering(task_source):
    f = task_source
    identity = source.source_identity(f['task'], f['root'], fresh=True)
    assert identity['verification_scope']['native_asset_bytes_rechecked'] is False
    assert identity['verification_scope']['all_retained_episodes_rechecked'] is False
    manifest = json.loads((f['directory']/'manifest.json').read_text())
    manifest['index']['episodes'][10]['steps'] += 1
    atomic_json(f['directory']/'manifest.json', manifest)
    with pytest.raises(ValueError, match='manifest/index'):
        source.source_identity(f['task'], f['root'], fresh=True)


@pytest.mark.parametrize('task', ['../CloseFridgeDrawer', 'UnknownTask', None, 'CloseFridgeDrawer.json'])
def test_unknown_or_unsafe_task(tmp_path, task):
    with pytest.raises(ValueError):
        source.prepare_input(tmp_path, task_id=task)


def test_symlink_and_official_source_destinations_are_refused(task_source):
    f = task_source
    link = f['root']/'linked'
    link.symlink_to(f['root'], target_is_directory=True)
    for destination in (link/'input', f['directory']/'output'):
        with pytest.raises(ValueError):
            source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)


def test_existing_installation_rechecks_complete_pool(task_source):
    f = task_source
    assert source.install_source(f['task'], f['root'], 'unused-existing-archive') == source.source_identity(
        f['task'], f['root'], fresh=True)
    f['arrays']['episode_000010'] = np.zeros((2, 12), dtype=np.float32)
    with pytest.raises(ValueError, match='float64'):
        source.install_source(f['task'], f['root'], 'unused-existing-archive')


def test_mid_conversion_changes_are_rejected_and_cleaned(task_source, monkeypatch):
    f = task_source
    original = source._read_actions
    def changed(path):
        result = original(path)
        Path(path).write_bytes(b'changed-mid-conversion')
        return result
    monkeypatch.setattr(source, '_read_actions', changed)
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=f['root']/'changed-output')
    assert not (f['root']/'changed-output').exists()
    assert not list(f['root'].glob('.preparing-mimicgen-task-*'))


@pytest.mark.parametrize('unsafe', ['duplicate', 'symlink', 'traversal'])
def test_archive_extraction_rejects_nonregular_or_unsafe_members(task_source, tmp_path, unsafe):
    import io
    import tarfile
    f = task_source
    runtime = tmp_path/'new-runtime'
    archive = tmp_path/'unsafe.tar'
    with tarfile.open(archive, 'w') as stream:
        entry = tarfile.TarInfo('../outside' if unsafe == 'traversal' else 'lerobot/meta/info.json')
        if unsafe == 'symlink':
            entry.type, entry.linkname = tarfile.SYMTYPE, '/tmp'
            stream.addfile(entry)
        else:
            entry.size = 2
            stream.addfile(entry, io.BytesIO(b'{}'))
            if unsafe == 'duplicate': stream.addfile(entry, io.BytesIO(b'{}'))
    f['binding'].update(sha256=file_hash(archive), size_bytes=archive.stat().st_size)
    atomic_json(f['configs']/(f['task']+'.json'), f['config'])
    with pytest.raises(ValueError):
        source.install_source(f['task'], runtime, archive)
    assert not list((runtime/'.local-data/source-replay').glob('.preparing-mimicgen-source-*'))
    assert not (tmp_path/'outside').exists()
