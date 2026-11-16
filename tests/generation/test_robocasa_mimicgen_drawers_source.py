import copy
import gzip
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation.robocasa_mimicgen_drawers import source
from local_platform.data_assets.dataset import atomic_json
from local_platform.native.content import digest
from local_platform.generation.source_replay import file_hash


MAPPING = {'end_effector_position': (0, 3), 'end_effector_rotation': (3, 6),
           'gripper_close': (6, 7), 'base_motion': (7, 11), 'control_mode': (11, 12)}
MODALITY = {'action': {key: {'original_key': 'action', 'start': start, 'end': end}
                      for key, start, end in [('base_motion', 0, 4), ('control_mode', 4, 5),
                      ('end_effector_position', 5, 8), ('end_effector_rotation', 8, 11),
                      ('gripper_close', 11, 12)]}}


@pytest.fixture(params=['OpenDrawer', 'CloseDrawer'])
def drawer_source(tmp_path, monkeypatch, request):
    task = request.param
    expected = copy.deepcopy(source.SOURCES[task])
    versions = {'robocasa_version': '0.5.1', 'robosuite_version': '1.5.2', 'mujoco_version': '3.3.1'}
    definition = dict(**expected, task_id=task, benchmark_id='robocasa', robot_id='PandaOmron',
                      control_mode='HYBRID_MOBILE_BASE_OSC_POSE', source_collection_versions=versions,
                      bootstrap_manifest=expected['id']+'.json')
    directory = tmp_path/'.local-data/source-replay'/expected['id']
    data = directory/'data'
    (data/'extras').mkdir(parents=True)
    (data/'meta').mkdir()
    (data/'data/chunk-000').mkdir(parents=True)
    controller = dict(type='HYBRID_MOBILE_BASE', body_parts={'right': {
        'type': 'OSC_POSE', 'input_type': 'delta', 'input_ref_frame': 'base'}})
    monkeypatch.setattr(source, 'CONTROLLER_SHA256', digest(controller))
    meta = dict(**versions, total=25, env=task, env_args=dict(type=1, env_name=task,
        env_kwargs=dict(env_name=task, robots='PandaOmron', controller_configs=controller,
                        obj_instance_split='pretrain', layout_ids=-2, style_ids=-2)))
    atomic_json(data/'extras/dataset_meta.json', meta)
    atomic_json(data/'meta/modality.json', MODALITY)
    atomic_json(data/'meta/info.json', {'fps': 20})
    arrays, states, episodes = {}, {}, []
    for index in range(10):
        steps, key = 2+index % 2, f'episode_{index:06d}'
        episode = data/'extras'/key
        episode.mkdir()
        arrays[key] = np.arange(steps*12, dtype=np.float64).reshape(steps, 12)+.1234567891234567
        arrays[key][0, 0] = -0.0
        states[key] = np.arange(steps*4, dtype=np.float64).reshape(steps, 4)+.00000000000003
        np.savez_compressed(episode/'states.npz', states=states[key])
        with gzip.open(episode/'model.xml.gz', 'wb') as stream:
            stream.write(b'<?xml version="1.0"?><mujoco>\n <worldbody/>\n</mujoco>')
        atomic_json(episode/'ep_meta.json', dict(object_cfgs=[], lang=task,
                                               fixture_refs={'drawer': 'drawer_main'}))
        (data/'data/chunk-000'/f'{key}.parquet').write_bytes(b'fixture-retained-actions')
        episodes.append(dict(key=key, steps=steps, state_width=4,
                             fixture_refs={'drawer': 'drawer_main'},
                             metadata_sha256=file_hash(episode/'ep_meta.json')))
    # Unselected source records remain provenance and are never opened here.
    episodes.extend(dict(key=f'episode_{i:06d}', steps=1, state_width=4)
                    for i in range(10, definition['episode_count']))
    asset = tmp_path/'.runtimes/sources/robocasa-source/robocasa/models/assets/test.obj'
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b'not-read-by-input-conversion')
    bootstrap = tmp_path/'bootstrap'
    bootstrap.mkdir()
    atomic_json(bootstrap/definition['bootstrap_manifest'], dict(resources=[]))
    definition['bootstrap_assets_sha256'] = file_hash(bootstrap/definition['bootstrap_manifest'])
    monkeypatch.setattr(source.registry, 'BOOTSTRAP_DIRECTORY', bootstrap)
    monkeypatch.setattr(source.registry, 'definition', lambda source_id: copy.deepcopy(definition))
    bindings = copy.deepcopy(source.SOURCES)
    bindings[task] = expected
    monkeypatch.setattr(source, 'SOURCES', bindings)

    def reseal():
        files = [dict(path=p.relative_to(data).as_posix(), size_bytes=p.stat().st_size, sha256=file_hash(p))
                 for p in sorted(data.rglob('*')) if p.is_file()]
        index = dict(schema_version='robocasa-registry-index.v1', files=files, episodes=episodes,
                     bootstrap_assets_sha256=definition['bootstrap_assets_sha256'],
                     assets=[dict(path=asset.relative_to(tmp_path).as_posix().replace('.runtimes/sources/', '.runtimes/'),
                                  sha256='a'*64, size_bytes=asset.stat().st_size)])
        definition['source_index_sha256'] = expected['source_index_sha256'] = digest(index)
        definition['dataset_meta_sha256'] = expected['dataset_meta_sha256'] = file_hash(data/'extras/dataset_meta.json')
        atomic_json(directory/'manifest.json', dict(schema_version='robocasa-registry-source.v1',
                                                   source=definition, index=index))
    reseal()

    def forward(native, modality):
        raw = np.empty_like(native)
        for key, item in modality['action'].items():
            start, end = MAPPING[key]
            raw[:, item['start']:item['end']] = native[:, start:end]
        return raw
    monkeypatch.setattr(source, '_official_forward', lambda root: (MAPPING, forward, {'sha256': 'b'*64}))
    monkeypatch.setattr(source, '_read_actions', lambda path: arrays[Path(path).stem].copy())
    return dict(root=tmp_path, task=task, data=data, directory=directory, definition=definition,
                episodes=episodes, arrays=arrays, states=states, asset=asset, reseal=reseal)


def test_conversion_preserves_exact_task_arrays_metadata_and_provenance(drawer_source):
    f = drawer_source
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], task_id=f['task'])
    assert result['schema_version'] == 'robocasa-mimicgen-input.v1'
    assert result['task_id'] == f['task']
    assert result['source_id'] == f['definition']['id']
    assert result['selection'] == dict(filter_key=None, n=10, ordering='retained LeRobot episode index')
    assert result['simulation_performed'] is False
    assert result['datagen_info_present'] is False
    assert result['original_hdf5_masks_recoverable'] is False
    assert result['verification_scope']['native_asset_bytes_rechecked'] is False
    assert result['source_identity'] == source.source_identity(f['task'], f['root'], fresh=True)
    assert file_hash(result['hdf5_path']) == result['sha256']
    assert json.loads(Path(result['provenance_path']).read_text()) == result
    with h5py.File(result['hdf5_path'], 'r') as h:
        assert set(h) == {'data'}
        assert len(h['data']) == 10
        assert h['data'].attrs['total'] == 25
        assert json.loads(h['data'].attrs['env_args'])['env_name'] == f['task']
        assert 'control_freq' not in json.loads(h['data'].attrs['env_args'])['env_kwargs']
        for i, row in enumerate(result['selected_episodes']):
            key, ep = f'episode_{i:06d}', h[f'data/demo_{i}']
            assert set(ep) == {'actions', 'states'}
            assert ep['states'][()].tobytes() == f['states'][key].tobytes()
            native = f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]]
            assert ep['actions'].dtype == np.float64
            assert ep['actions'][()].tobytes() == native.tobytes()
            assert ep.attrs['platform_source_episode'] == row['source_episode'] == key
            assert row['official_forward_roundtrip_bitwise'] is True
            assert ep.attrs['ep_meta'] == (f['data']/'extras'/key/'ep_meta.json').read_text()
            with gzip.open(f['data']/'extras'/key/'model.xml.gz', 'rt') as stream:
                assert ep.attrs['model_file'] == stream.read()
    assert all(p.read_bytes() == value for p, value in before.items())
    with pytest.raises(FileExistsError):
        source.prepare_input(f['root'], task_id=f['task'])


@pytest.mark.parametrize('bad_n', [0, 1, 9, 11, True, 10.0])
def test_only_the_frozen_first_ten_are_permitted(drawer_source, bad_n):
    with pytest.raises(ValueError, match='first ten'):
        source.prepare_input(drawer_source['root'], task_id=drawer_source['task'], n=bad_n)


@pytest.mark.parametrize('task', ['PickPlaceCounterToSink', 'OpenFridgeDrawer', 'open_drawer', None])
def test_unknown_tasks_cannot_select_a_source(tmp_path, task):
    with pytest.raises(ValueError, match='OpenDrawer and CloseDrawer'):
        source.prepare_input(tmp_path, task_id=task)


def test_selected_source_proof_does_not_claim_asset_or_full_pool_rehash(drawer_source, monkeypatch):
    f = drawer_source
    original = source.checked_file
    checked = []
    def track(path, expected, *, fresh):
        checked.append((str(path), fresh))
        return original(path, expected, fresh=fresh)
    monkeypatch.setattr(source, 'checked_file', track)
    identity = source.source_identity(f['task'], f['root'], fresh=True)
    assert len(checked) == 43
    assert all(fresh for _, fresh in checked)
    assert all('/data/' in path for path, _ in checked)
    assert not any('/.runtimes/' in path for path, _ in checked)
    assert len(identity['episodes']) == f['definition']['episode_count']
    assert identity['verification_scope']['all_retained_episodes_rechecked'] is False
    assert identity['asset_bindings_sha256'] == digest([dict(
        path=f['asset'].relative_to(f['root']).as_posix().replace('.runtimes/sources/', '.runtimes/'), resolved_path=str(f['asset']), sha256='a'*64)])


@pytest.mark.parametrize('change', ['robot', 'task', 'controller', 'split', 'fps'])
def test_exact_metadata_binding_is_checked_beyond_manifest(drawer_source, change):
    f = drawer_source
    meta_path = f['data']/'extras/dataset_meta.json'
    meta = json.loads(meta_path.read_text())
    kwargs = meta['env_args']['env_kwargs']
    if change == 'robot':
        kwargs['robots'] = 'OtherRobot'
    elif change == 'task':
        kwargs['env_name'] = 'OtherTask'
    elif change == 'controller':
        kwargs['controller_configs']['body_parts']['right']['input_ref_frame'] = 'world'
    elif change == 'split':
        kwargs['obj_instance_split'] = 'test'
    else:
        atomic_json(f['data']/'meta/info.json', {'fps': 10})
    atomic_json(meta_path, meta)
    f['reseal']()
    with pytest.raises(ValueError, match='task|controller'):
        source.source_identity(f['task'], f['root'], fresh=True)


@pytest.mark.parametrize('change', ['state_dtype', 'state_shape', 'state_nan', 'state_fields',
                                   'actions_dtype', 'actions_nan', 'actions_shape', 'roundtrip',
                                   'source_changed', 'manifest_changed'])
def test_bad_or_changed_conversion_cleans_partial_output(drawer_source, monkeypatch, change):
    f = drawer_source
    ep = f['data']/'extras/episode_000000'
    if change.startswith('state_'):
        value = f['states']['episode_000000'].copy()
        if change == 'state_dtype':
            value = value.astype(np.float32)
        elif change == 'state_shape':
            value = value[:1]
        elif change == 'state_nan':
            value[0, 0] = np.nan
        np.savez_compressed(ep/'states.npz', **{('extra' if change == 'state_fields' else 'states'): value})
        f['reseal']()
    elif change.startswith('actions_'):
        value = f['arrays']['episode_000000'].copy()
        if change == 'actions_dtype':
            value = value.astype(np.float32)
        elif change == 'actions_nan':
            value[0, 0] = np.nan
        else:
            value = value[:, :11]
        monkeypatch.setattr(source, '_read_actions', lambda path: value)
    elif change == 'roundtrip':
        mapping, forward, helper = source._official_forward(f['root'])
        monkeypatch.setattr(source, '_official_forward', lambda root: (
            mapping, lambda x, m: forward(x, m).astype(np.float32), helper))
    else:
        original = source._read_actions
        def changed(path):
            result = original(path)
            if change == 'source_changed':
                Path(path).write_bytes(b'changed-actions')
            else:
                manifest_path = f['directory']/'manifest.json'
                manifest_path.write_bytes(manifest_path.read_bytes()+b' ')
            return result
        monkeypatch.setattr(source, '_read_actions', changed)
    destination = f['root']/'converted'
    with pytest.raises(ValueError):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=destination)
    assert not destination.exists()
    assert not list(f['root'].glob('.preparing-mimicgen-drawers-*'))


def test_source_index_and_episode_metadata_tampering_fail(drawer_source):
    f = drawer_source
    manifest_path = f['directory']/'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['index']['episodes'][0]['steps'] += 1
    atomic_json(manifest_path, manifest)
    with pytest.raises(ValueError, match='manifest/index'):
        source.source_identity(f['task'], f['root'], fresh=True)
    f['reseal']()
    (f['data']/'extras/episode_000000/ep_meta.json').write_text('{"object_cfgs": []}')
    with pytest.raises(ValueError, match='size|checksum'):
        source.source_identity(f['task'], f['root'], fresh=True)


def test_output_paths_and_source_symlinks_are_rejected(drawer_source):
    f = drawer_source
    with pytest.raises(ValueError, match='inside official sources'):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=f['data']/'output')
    link = f['root']/'output-link'
    link.symlink_to(f['root'], target_is_directory=True)
    with pytest.raises(ValueError, match='symlinks'):
        source.prepare_input(f['root'], task_id=f['task'], output_directory=link/'output')
    ep = f['data']/'extras/episode_000000'
    moved = f['root']/'moved-episode'
    ep.rename(moved)
    ep.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match='symlinks'):
        source.source_identity(f['task'], f['root'], fresh=True)
