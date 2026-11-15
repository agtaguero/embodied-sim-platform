"""The oven source uses the existing lossless converter without inferred fields."""
import json

import h5py

from local_platform.generation import robocasa_mimicgen_tasks_source as source
from local_platform.generation.source_replay import file_hash
from tests.generation.test_robocasa_mimicgen_tasks_source import make_task_source


def test_preheat_preserves_original_oven_refs_empty_objects_and_absent_fields(tmp_path, monkeypatch):
    fixture = make_task_source(tmp_path, monkeypatch, 'PreheatOven')
    original = {}
    for index, episode in enumerate(fixture['episodes']):
        metadata = dict(fixture_refs={'oven': f'oven_left_group_{index + 1}'},
                        object_cfgs=[], lang='Preheat the oven. 原始字段')
        path = fixture['data']/'extras'/episode['key']/'ep_meta.json'
        raw = (json.dumps(metadata, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        path.write_bytes(raw)
        original[episode['key']] = raw
        episode.update(fixture_refs=metadata['fixture_refs'], metadata_sha256=file_hash(path))
    fixture['reseal']()

    index = source.build_index(fixture['data'], fixture['root'], fixture['binding'])
    assert len(index['episodes']) == 11
    result = source.prepare_input(fixture['root'], task_id='PreheatOven')
    assert result['selection'] == dict(filter_key=None, n=10, ordering='retained LeRobot episode index')
    with h5py.File(result['hdf5_path']) as dataset:
        assert 'mask' not in dataset
        assert set(dataset['data']) == {f'demo_{i}' for i in range(10)}
        kwargs = json.loads(dataset['data'].attrs['env_args'])['env_kwargs']
        assert not {'gripper_types', 'enable_fixtures', 'update_fxtr_cfg_dict'} & set(kwargs)
        for number, row in enumerate(result['selected_episodes']):
            demo = dataset[f'data/demo_{number}']
            key = row['source_episode']
            assert demo.attrs['ep_meta'].encode('utf-8') == original[key]
            metadata = json.loads(demo.attrs['ep_meta'])
            assert metadata['fixture_refs'] == index['episodes'][number]['fixture_refs']
            assert metadata['object_cfgs'] == []
            assert 'task_refs' not in metadata and 'refs' not in metadata
            assert row['ep_meta_sha256'] == index['episodes'][number]['metadata_sha256']
            assert set(demo) == {'actions', 'states'}
