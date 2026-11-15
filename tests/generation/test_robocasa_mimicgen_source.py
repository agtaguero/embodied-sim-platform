from local_platform.generation.robocasa_shared import source_conversion
import copy
import gzip
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from local_platform.generation import robocasa_mimicgen_source as source
from local_platform.data_assets.dataset import atomic_json
from local_platform.generation.source_replay import file_hash


MAPPING = {'end_effector_position': (0, 3), 'end_effector_rotation': (3, 6),
           'gripper_close': (6, 7), 'base_motion': (7, 11), 'control_mode': (11, 12)}
MODALITY = {'action': {key: {'original_key': 'action', 'start': start, 'end': end}
                      for key, start, end in [('base_motion', 0, 4), ('control_mode', 4, 5),
                      ('end_effector_position', 5, 8), ('end_effector_rotation', 8, 11),
                      ('gripper_close', 11, 12)]}}


@pytest.fixture
def retained_source(tmp_path, monkeypatch):
    directory = tmp_path/'.local-data/source-replay'/source.SOURCE_ID
    data = directory/'data'
    (data/'extras').mkdir(parents=True)
    (data/'meta').mkdir()
    (data/'data/chunk-000').mkdir(parents=True)
    versions = {'robocasa_version': '0.5.1', 'robosuite_version': '1.5.2', 'mujoco_version': '3.3.1'}
    definition = dict(id=source.SOURCE_ID, task_id='PickPlaceCounterToSink',
        robot_id='PandaOmron', control_mode='HYBRID_MOBILE_BASE_OSC_POSE',
        source_collection_versions=versions)
    meta = dict(**versions, total=5, env='PickPlaceCounterToSink', env_args=dict(
        type=1, env_name='PickPlaceCounterToSink', env_kwargs=dict(
            env_name='PickPlaceCounterToSink', robots='PandaOmron', controller_configs=dict(
                type='HYBRID_MOBILE_BASE', body_parts={'right': {'type': 'OSC_POSE'}}))))
    atomic_json(data/'extras/dataset_meta.json', meta)
    atomic_json(data/'meta/modality.json', MODALITY)
    arrays, states, episodes = {}, {}, []
    for index, steps in enumerate([2, 3]):
        key = f'episode_{index:06d}'
        ep = data/'extras'/key
        ep.mkdir()
        raw = np.arange(steps*12, dtype=np.float64).reshape(steps, 12)
        raw += np.float64('0.1234567891234567')
        raw[0, 0] = -0.0
        arrays[key] = raw
        states[key] = np.arange(steps*4, dtype=np.float64).reshape(steps, 4)+.00000000000003
        np.savez_compressed(ep/'states.npz', states=states[key])
        with gzip.open(ep/'model.xml.gz', 'wb') as stream:
            stream.write(b'<?xml version="1.0"?><mujoco>\n <worldbody/>\n</mujoco>')
        (ep/'ep_meta.json').write_text('{"object_cfgs": [], "lang": "pick bowl", "layout_id": 1}\n')
        (data/'data/chunk-000'/f'{key}.parquet').write_bytes(b'fixture-actions')
        episodes.append(dict(key=key, steps=steps, state_width=4))
    files = [dict(path=p.relative_to(data).as_posix(), size_bytes=p.stat().st_size, sha256=file_hash(p))
             for p in sorted(data.rglob('*')) if p.is_file()]
    atomic_json(directory/'manifest.json', {'index': {'files': files}})
    fixed = dict(source=definition, directory=str(directory), episodes=episodes,
                 manifest_sha256=file_hash(directory/'manifest.json'))
    calls = []
    def identity(source_id, root, *, fresh):
        calls.append((source_id, root, fresh))
        return copy.deepcopy(fixed)
    monkeypatch.setattr(source.robocasa_sources, 'source_identity', identity)
    monkeypatch.setattr(source, '_read_actions', lambda path: arrays[Path(path).stem].copy())
    helper = tmp_path/'.runtimes/sources/robocasa-source'/source_conversion.HELPER
    helper.parent.mkdir(parents=True)
    # Same pure slice algorithm as the pinned official helper; no simulator import.
    helper.write_text('ACTION_KEY_ORDERING_HDF5 = '+repr(MAPPING)+'\n'+
        'def reorder_hdf5_action(action_hdf5, modality_dict):\n'
        '    reordered_action = np.zeros_like(action_hdf5)\n'
        '    for key, info in modality_dict["action"].items():\n'
        '        start, end = ACTION_KEY_ORDERING_HDF5[key]\n'
        '        reordered_action[:, info["start"]:info["end"]] = action_hdf5[:, start:end]\n'
        '    return reordered_action\n')
    monkeypatch.setattr(source_conversion, 'verified_source', lambda name, path: dict(revision='fixed-test-commit'))
    return dict(root=tmp_path, data=data, arrays=arrays, states=states, fixed=fixed, calls=calls, helper=helper)


def test_retained_arrays_text_and_provenance_survive_hdf5_transfer(retained_source):
    f = retained_source
    before = {p: p.read_bytes() for p in f['data'].rglob('*') if p.is_file()}
    result = source.prepare_input(f['root'], n=2)
    assert f['calls'][0][2] is True
    assert result['selection'] == dict(filter_key=None, n=2, ordering='retained LeRobot episode index')
    assert result['original_published_hdf5'] is False
    assert result['original_hdf5_demo_names_recoverable'] is False
    assert result['original_hdf5_masks_recoverable'] is False
    assert file_hash(result['hdf5_path']) == result['sha256']
    assert json.loads(Path(result['provenance_path']).read_text()) == result
    with h5py.File(result['hdf5_path'], 'r') as h:
        assert set(h) == {'data'}
        assert h['data'].attrs['total'] == 5
        assert json.loads(h['data'].attrs['env_args'])['env_name'] == 'PickPlaceCounterToSink'
        for index in range(2):
            key = f'episode_{index:06d}'
            ep = h[f'data/demo_{index}']
            assert set(ep) == {'actions', 'states'}
            assert ep['states'][()].tobytes() == f['states'][key].tobytes()
            native = f['arrays'][key][:, [5,6,7,8,9,10,11,0,1,2,3,4]]
            assert ep['actions'].dtype == np.float64
            assert ep['actions'][()].tobytes() == native.tobytes()
            assert ep.attrs['num_samples'] == len(native)
            assert ep.attrs['platform_source_episode'] == key
            assert ep.attrs['ep_meta'] == (f['data']/'extras'/key/'ep_meta.json').read_text()
            with gzip.open(f['data']/'extras'/key/'model.xml.gz', 'rt') as stream:
                assert ep.attrs['model_file'] == stream.read()
    assert all(p.read_bytes() == value for p, value in before.items())
    with pytest.raises(FileExistsError):
        source.prepare_input(f['root'], n=2)


@pytest.mark.parametrize('bad_n', [0, -1, True, 1.5, 3])
def test_invalid_selection_is_rejected(retained_source, bad_n):
    with pytest.raises(ValueError):
        source.prepare_input(retained_source['root'], n=bad_n)


def test_actions_must_be_bitwise_reversible(retained_source):
    raw = retained_source['arrays']['episode_000000']
    mapping, forward, _ = source._official_forward(retained_source['root'])
    with pytest.raises(ValueError, match='float64'):
        source._native_actions(raw.astype(np.float32), MODALITY, mapping, forward)
    changed = raw.copy(); changed[0,0] = np.nan
    with pytest.raises(ValueError, match='finite'):
        source._native_actions(changed, MODALITY, mapping, forward)
    bad_modality = copy.deepcopy(MODALITY)
    bad_modality['action']['control_mode'].update(start=0, end=1)
    with pytest.raises(ValueError, match='bijective'):
        source._native_actions(raw, bad_modality, mapping, forward)
    with pytest.raises(ValueError, match='bitwise reversible'):
        source._native_actions(raw, MODALITY, mapping, lambda x, m: forward(x, m).astype(np.float32))


@pytest.mark.parametrize('change', ['state_shape', 'state_dtype', 'metadata', 'missing_model', 'source_changed'])
def test_missing_invalid_or_changed_source_aborts_without_partial_output(retained_source, change):
    f = retained_source
    ep = f['data']/'extras/episode_000000'
    if change == 'state_shape':
        np.savez_compressed(ep/'states.npz', states=np.ones((3,4), dtype=np.float64))
    elif change == 'state_dtype':
        np.savez_compressed(ep/'states.npz', states=np.ones((2,4), dtype=np.float32))
    elif change == 'metadata':
        meta = json.loads((f['data']/'extras/dataset_meta.json').read_text())
        meta['env_args']['env_kwargs']['robots'] = 'OtherRobot'
        atomic_json(f['data']/'extras/dataset_meta.json', meta)
    elif change == 'missing_model':
        (ep/'model.xml.gz').unlink()
    else:
        (f['data']/'data/chunk-000/episode_000000.parquet').write_bytes(b'changed-actions')
    destination = f['root']/'new-input'
    with pytest.raises((ValueError, FileNotFoundError)):
        source.prepare_input(f['root'], n=1, output_directory=destination)
    assert not destination.exists()
    assert not list(destination.parent.glob('.preparing-mimicgen-*'))


def test_output_does_not_target_official_source_or_symlink(retained_source):
    f = retained_source
    with pytest.raises(ValueError, match='inside official sources'):
        source.prepare_input(f['root'], n=1, output_directory=f['data']/'new')
    link = f['root']/'output-link'; link.symlink_to(f['root'], target_is_directory=True)
    with pytest.raises(ValueError, match='symlinks'):
        source.prepare_input(f['root'], n=1, output_directory=link/'new')
