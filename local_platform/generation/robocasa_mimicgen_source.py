"""Lossless transfer of retained official LeRobot fields into MimicGen input.

This does not recreate the original published HDF5, its demo names, or its masks.
No simulator runs here; official prepare_src_dataset must supply datagen_info.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import numpy as np

from . import robocasa_sources
from local_platform.data_assets.dataset import atomic_json, load_arrays, read_json
from local_platform.native.content import digest
from .source_replay import checked_file, file_hash

from .robocasa_shared.source_conversion import (
    SCHEMA, _array_record, _metadata, _native_actions, _official_forward, _read_actions,
)

SOURCE_ID = 'robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2'


def prepare_input(runtime_root, *, source_id=SOURCE_ID, n=10, output_directory=None):
    """Create source.hdf5 and provenance.json, refusing any existing destination.

    ``n`` selects the first retained LeRobot episodes in the fixed source index.
    Generated demo_0..N are platform labels; no original HDF5 mask is invented.
    Requires the generation runtime's h5py/pyarrow, but performs no simulation.
    """
    import h5py

    if source_id != SOURCE_ID:
        raise ValueError('Only the reviewed PickPlaceCounterToSink source is supported')
    if type(n) is not int or n < 1:
        raise ValueError('n must be a positive integer')
    root = Path(runtime_root).resolve()
    destination = (Path(output_directory) if output_directory is not None else
                   root/'.local-data/generation-inputs/robocasa-mimicgen'/f'{source_id}-first{n}')
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('MimicGen input destination already exists: '+str(destination))
    for parent in destination.parents:
        if parent.is_symlink():
            raise ValueError('MimicGen input destination cannot traverse symlinks')
    source_root = root/'.local-data/source-replay'
    if destination.resolve().is_relative_to(source_root.resolve()):
        raise ValueError('MimicGen input must not be written inside official sources')
    fixed = robocasa_sources.source_identity(source_id, root, fresh=True)
    source = fixed['source']
    if (source.get('task_id') != 'PickPlaceCounterToSink'
            or source.get('robot_id') != 'PandaOmron'
            or source.get('control_mode') != 'HYBRID_MOBILE_BASE_OSC_POSE'):
        raise ValueError('Unexpected fixed source identity')
    if n > len(fixed['episodes']):
        raise ValueError('n exceeds the retained source episode count')
    selected = fixed['episodes'][:n]
    data = Path(fixed['directory'])/'data'
    meta = _metadata(data, source)
    modality = read_json(data/'meta/modality.json')
    mapping, forward, helper_identity = _official_forward(root)
    source_manifest = read_json(Path(fixed['directory'])/'manifest.json')
    files = {item['path']: item for item in source_manifest['index']['files']}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.preparing-mimicgen-', dir=destination.parent))
    provenance = dict(schema_version=SCHEMA, classification='platform_adapted_official_lerobot_input',
        original_published_hdf5=False, source_identity=fixed, official_forward=helper_identity,
        selection=dict(filter_key=None, n=n, ordering='retained LeRobot episode index'),
        original_hdf5_demo_names_recoverable=False, original_hdf5_masks_recoverable=False,
        datagen_info_present=False, simulation_performed=False,
        original_dataset_metadata=meta, selected_episodes=[])
    used_files = {'extras/dataset_meta.json', 'meta/modality.json'}
    try:
        hdf5 = temporary/'source.hdf5'
        with h5py.File(hdf5, 'x') as out:
            group = out.create_group('data')
            for key, value in meta.items():
                if key == 'total':
                    continue
                group.attrs[key] = json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (dict, list)) else value
            total = 0
            for index, episode in enumerate(selected):
                key = episode.get('key', '')
                if not re.fullmatch(r'episode_[0-9]{6}', key):
                    raise ValueError('Invalid retained source episode key')
                episode_path = data/'extras'/key
                action_path = data/'data/chunk-000'/f'{key}.parquet'
                raw = _read_actions(action_path)
                actions = _native_actions(raw, modality, mapping, forward)
                values = load_arrays(episode_path/'states.npz')
                if set(values) != {'states'}:
                    raise ValueError('Source state archive has unexpected fields')
                states = values['states']
                if (states.dtype != np.dtype('float64') or states.ndim != 2
                        or states.shape != (len(actions), episode['state_width'])
                        or len(actions) != episode['steps'] or not np.isfinite(states).all()):
                    raise ValueError('Source states differ from the retained float64 layout')
                model, _ = robocasa_sources.read_model(episode_path/'model.xml.gz')
                ep_meta_path = episode_path/'ep_meta.json'
                ep_meta = read_json(ep_meta_path)
                if not isinstance(ep_meta, dict) or not isinstance(ep_meta.get('object_cfgs'), list):
                    raise ValueError('Source episode metadata is invalid')
                ep_text = ep_meta_path.read_text(encoding='utf-8')
                label = f'demo_{index}'
                demo = group.create_group(label)
                demo.create_dataset('states', data=states)
                demo.create_dataset('actions', data=actions)
                demo.attrs['num_samples'] = len(actions)
                demo.attrs['model_file'] = model
                demo.attrs['ep_meta'] = ep_text
                demo.attrs['platform_source_episode'] = key
                row = dict(hdf5_demo=label, source_episode=key, samples=len(actions),
                    actions=_array_record(actions), retained_lerobot_actions=_array_record(raw),
                    states=_array_record(states), model_sha256=hashlib.sha256(model.encode()).hexdigest(),
                    ep_meta_sha256=hashlib.sha256(ep_text.encode()).hexdigest(),
                    official_forward_roundtrip_bitwise=True)
                provenance['selected_episodes'].append(row)
                used_files.update([f'data/chunk-000/{key}.parquet', f'extras/{key}/states.npz',
                                   f'extras/{key}/model.xml.gz', f'extras/{key}/ep_meta.json'])
                total += len(actions)
            group.attrs['total'] = total
            out.attrs['platform_input_schema'] = SCHEMA
            out.attrs['platform_source_identity_sha256'] = digest(fixed)
        # Bind the bytes actually read to the already fresh-verified source.
        for relative in sorted(used_files):
            if relative not in files:
                raise ValueError('Input file is not covered by official source manifest')
            checked_file(data/relative, files[relative], fresh=True)
        if file_hash(Path(fixed['directory'])/'manifest.json') != fixed['manifest_sha256']:
            raise ValueError('Official source manifest changed during conversion')
        provenance.update(hdf5_path=str(destination/'source.hdf5'),
            provenance_path=str(destination/'provenance.json'), sha256=file_hash(hdf5),
            size_bytes=hdf5.stat().st_size, total_samples=total)
        atomic_json(temporary/'provenance.json', provenance)
        # rename refuses an existing non-empty output and avoids partial artifacts.
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('MimicGen input destination appeared during conversion')
        temporary.rename(destination)
        return provenance
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
