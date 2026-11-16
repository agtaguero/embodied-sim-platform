"""Offline conversion for the frozen official TurnSinkSpout source.

Task metadata checks stay local; complete indexing and lossless publication
use the shared task source implementation.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import load_arrays, read_json
from local_platform.native.content import canonical
from .robocasa_sources import read_model
from .source_replay import file_hash

SOURCE_IDS = {
    'TurnSinkSpout': 'robocasa-turn-sink-spout-pretrain-20250820-mimicgen-v1',
}


def _task(task_id):
    if not isinstance(task_id, str) or task_id not in SOURCE_IDS:
        raise ValueError('Offline TurnSinkSpout converter requires a frozen TurnSinkSpout task')
    return task_id


def _source(source):
    if not isinstance(source, dict):
        raise ValueError('Invalid TurnSinkSpout source binding')
    task_id = _task(source.get('task_id'))
    if source.get('id') != SOURCE_IDS[task_id]:
        raise ValueError('TurnSinkSpout source differs from the frozen source ID')
    return source


def _payload(data, episode, modality, mapping, forward):
    """Same payload checks as base, preserving empty refs and object metadata."""
    data = Path(data)
    _task(read_json(data/'extras/dataset_meta.json').get('env'))
    key = episode['key']
    directory = data/'extras'/key
    raw = base._read_actions(data/'data/chunk-000'/f'{key}.parquet')
    actions = base._native_actions(raw, modality, mapping, forward)
    values = load_arrays(directory/'states.npz')
    if set(values) != {'states'}:
        raise ValueError('Source state archive has unexpected fields')
    states = values['states']
    if (states.dtype != np.dtype('float64') or states.ndim != 2 or not states.shape[1]
            or len(states) != len(actions) or not np.isfinite(states).all()):
        raise ValueError('Source states require finite float64 T by state-width values')
    model, tree = read_model(directory/'model.xml.gz')
    metadata = read_json(directory/'ep_meta.json')
    objects = metadata.get('object_cfgs') if isinstance(metadata, dict) else None
    if (not isinstance(metadata, dict) or metadata.get('fixture_refs') != {}
            or not isinstance(objects, list) or not objects
            or any(not isinstance(obj, dict) or not isinstance(obj.get('info'), dict)
                   or not isinstance(obj['info'].get('mjcf_path'), str)
                   or not obj['info']['mjcf_path'] for obj in objects)):
        raise ValueError('Official TurnSinkSpout episode requires empty fixture_refs and object_cfgs with MJCF paths')
    task_refs = metadata.get('task_refs')
    if (not isinstance(task_refs, dict) or task_refs.get('behavior') not in ('left', 'right')
            or task_refs.get('init_sink_mode') not in ('on', 'off')):
        raise ValueError('Official TurnSinkSpout episode requires original task_refs direction and faucet mode')
    canonical(metadata)
    return raw, actions, states, model, tree, metadata


def build_index(data, runtime_root, source):
    return base.index_source(data, runtime_root, _source(source), _payload)


def prepare_input(runtime_root, *, task_id, n=10, output_directory=None):
    source = _source(base.definition(_task(task_id)))
    conversion = dict(
        module_path='local_platform/generation/robocasa_mimicgen_sink_spout_source.py',
        module_sha256=file_hash(Path(__file__)),
        base_module_path='local_platform/generation/robocasa_mimicgen_tasks_source.py',
        base_module_sha256=file_hash(Path(base.__file__)),
        episode_metadata_contract='official_empty_fixture_refs_nonempty_object_cfgs_and_spout_task_refs')
    return base.convert_input(runtime_root, source, _payload, n=n,
                              output_directory=output_directory, conversion=conversion)
