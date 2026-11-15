"""Offline conversion for the frozen official TurnOnToaster source.

The observed source has empty fixture_refs, one original sandwich-bread object
with toaster placement/reset-region metadata, and no task_refs or refs fields.
Preserve original metadata bytes and every model/object resource reference.
Reuse unchanged generic array, XML and identity helpers; no simulation or
fixture-state mutation occurs during this exact-source conversion.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np

from . import robocasa_mimicgen_tasks_source as base
from local_platform.data_assets.dataset import atomic_json, canonical, digest, load_arrays, read_json
from .robocasa_sources import asset_logical_path, asset_path, read_model
from .source_replay import file_hash

SOURCE_IDS = {
    'TurnOnToaster': 'robocasa-turn-on-toaster-pretrain-20250820-mimicgen-v1',
}


def _task(task_id):
    if not isinstance(task_id, str) or task_id not in SOURCE_IDS:
        raise ValueError('Offline TurnOnToaster converter requires a frozen TurnOnToaster task')
    return task_id


def _source(source):
    if not isinstance(source, dict):
        raise ValueError('Invalid TurnOnToaster source binding')
    task_id = _task(source.get('task_id'))
    if source.get('id') != SOURCE_IDS[task_id]:
        raise ValueError('TurnOnToaster source differs from the frozen source ID')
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
            or not isinstance(objects, list) or len(objects) != 1
            or not isinstance(objects[0], dict) or not isinstance(objects[0].get('info'), dict)
            or not isinstance(objects[0]['info'].get('mjcf_path'), str)
            or not objects[0]['info']['mjcf_path']):
        raise ValueError('Official TurnOnToaster episode requires empty fixture_refs and one object with an MJCF path')
    if 'task_refs' in metadata or 'refs' in metadata:
        raise ValueError('Official TurnOnToaster episode requires absent task_refs and refs')
    obj = objects[0]
    if (obj.get('name') != 'obj' or obj.get('obj_groups') != 'sandwich_bread'
            or not isinstance(obj.get('placement'), dict)
            or not isinstance(obj['placement'].get('fixture'), str) or not obj['placement']['fixture']
            or not isinstance(obj.get('reset_region'), dict)
            or not isinstance(obj['reset_region'].get('name'), str) or not obj['reset_region']['name']):
        raise ValueError('Official TurnOnToaster episode requires the original bread object, placement and reset region')
    canonical(metadata)
    return raw, actions, states, model, tree, metadata


def build_index(data, runtime_root, source):
    """Validate the complete retained pool while preserving original empty refs."""
    source = _source(source)
    data, root = Path(data), Path(runtime_root)
    meta = base._task_metadata(data, source)
    resources = base.bootstrap_assets(source, root, fresh=True)
    assets = {r['path']: r for r in resources}
    files, episodes = [], []
    for path in sorted(data.rglob('*')):
        if path.is_symlink():
            raise ValueError('Source contains a symlink')
        if path.is_file():
            files.append(dict(path=path.relative_to(data).as_posix(), size_bytes=path.stat().st_size,
                              sha256=file_hash(path)))
    modality = read_json(data/'meta/modality.json')
    mapping, forward, _ = base._official_forward(root)
    for number, directory in enumerate(sorted((data/'extras').glob('episode_*'))):
        if directory.name != f'episode_{number:06d}':
            raise ValueError('Complete source episode order differs')
        episode = dict(key=directory.name)
        raw, actions, states, model, tree, metadata = _payload(data, episode, modality, mapping, forward)
        references = [n.get('file') for n in tree.iter() if n.get('file')]
        references.extend(obj['info']['mjcf_path'] for obj in metadata['object_cfgs'])
        for name in references:
            relative = asset_logical_path(asset_path(name, root), root)
            if relative not in assets:
                raise ValueError('Source resource is outside the frozen bootstrap subset: '+relative)
        episodes.append(dict(key=directory.name, steps=len(actions), state_width=states.shape[1],
                             fixture_refs=metadata['fixture_refs'],
                             metadata_sha256=file_hash(directory/'ep_meta.json')))
    if len(episodes) != source['episode_count'] or sum(e['steps'] for e in episodes) != meta['total']:
        raise ValueError('Complete source episode/sample count differs')
    base._selected_files(episodes, source)
    return dict(schema_version='robocasa-registry-index.v1', files=files, episodes=episodes,
                assets=resources, bootstrap_assets_sha256=source['bootstrap_assets_sha256'])


def prepare_input(runtime_root, *, task_id, n=10, output_directory=None):
    """Convert first ten demos losslessly; record the isolated converter identity."""
    import h5py

    source = _source(base.definition(_task(task_id)))
    if type(n) is not int or n != base.SOURCE_COUNT:
        raise ValueError('Input requires exactly the frozen first ten episodes')
    root = Path(runtime_root).resolve()
    destination = (Path(output_directory) if output_directory is not None else
                   root/'.local-data/generation-inputs/robocasa-mimicgen-tasks'/f'{source["id"]}-first10').absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('MimicGen input destination already exists: '+str(destination))
    if any(p.is_symlink() for p in destination.parents):
        raise ValueError('MimicGen input destination cannot traverse symlinks')
    if destination.resolve().is_relative_to((root/'.local-data/source-replay').resolve()):
        raise ValueError('MimicGen input must not be written inside official sources')
    fixed = base.source_identity(task_id, root, fresh=True)
    selected, data = fixed['episodes'][:n], Path(fixed['directory'])/'data'
    meta, modality = base._task_metadata(data, source), read_json(data/'meta/modality.json')
    mapping, forward, helper = base._official_forward(root)
    conversion = dict(
        module_path='local_platform/generation/robocasa_mimicgen_toaster_power_source.py',
        module_sha256=file_hash(Path(__file__)),
        base_module_path='local_platform/generation/robocasa_mimicgen_tasks_source.py',
        base_module_sha256=file_hash(Path(base.__file__)),
        episode_metadata_contract='official_empty_fixture_refs_one_bread_object_absent_task_refs_and_refs')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.preparing-mimicgen-task-', dir=destination.parent))
    provenance = dict(schema_version=base.SCHEMA, task_id=task_id, source_id=source['id'],
        classification='platform_adapted_official_lerobot_input', original_published_hdf5=False,
        source_identity=fixed, official_forward=helper, platform_conversion=conversion,
        selection=dict(filter_key=None, n=n, ordering='retained LeRobot episode index'),
        original_hdf5_demo_names_recoverable=False, original_hdf5_masks_recoverable=False,
        datagen_info_present=False, simulation_performed=False,
        verification_scope=dict(base.VERIFICATION_SCOPE), original_dataset_metadata=meta, selected_episodes=[])
    try:
        hdf5 = temporary/'source.hdf5'
        with h5py.File(hdf5, 'x') as out:
            group = out.create_group('data')
            for key, value in meta.items():
                if key != 'total':
                    group.attrs[key] = json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (dict, list)) else value
            total = 0
            for i, episode in enumerate(selected):
                raw, actions, states, model, _, _ = _payload(data, episode, modality, mapping, forward)
                if states.shape != (episode['steps'], episode['state_width']):
                    raise ValueError('Source payload differs from indexed layout')
                ep_text = (data/'extras'/episode['key']/'ep_meta.json').read_bytes().decode('utf-8')
                label = f'demo_{i}'
                demo = group.create_group(label)
                demo.create_dataset('states', data=states)
                demo.create_dataset('actions', data=actions)
                demo.attrs.update(num_samples=len(actions), model_file=model, ep_meta=ep_text,
                                  platform_source_episode=episode['key'])
                provenance['selected_episodes'].append(dict(hdf5_demo=label, source_episode=episode['key'],
                    samples=len(actions), actions=base._array_record(actions), retained_lerobot_actions=base._array_record(raw),
                    states=base._array_record(states), model_sha256=hashlib.sha256(model.encode()).hexdigest(),
                    ep_meta_sha256=hashlib.sha256(ep_text.encode()).hexdigest(), official_forward_roundtrip_bitwise=True))
                total += len(actions)
            group.attrs['total'] = total
            out.attrs.update(platform_input_schema=base.SCHEMA, platform_task_id=task_id,
                             platform_source_identity_sha256=digest(fixed))
        if base.source_identity(task_id, root, fresh=True) != fixed:
            raise ValueError('Official source changed during conversion')
        provenance.update(hdf5_path=str(destination/'source.hdf5'), provenance_path=str(destination/'provenance.json'),
                          sha256=file_hash(hdf5), size_bytes=hdf5.stat().st_size, total_samples=total)
        atomic_json(temporary/'provenance.json', provenance)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('MimicGen input destination appeared during conversion')
        temporary.rename(destination)
        return provenance
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
