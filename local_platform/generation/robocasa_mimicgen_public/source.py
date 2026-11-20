"""Lossless offline adaptation of the selected public demonstrations."""
import json
from pathlib import Path

import numpy as np

from local_platform.data_assets.dataset import load_arrays, read_json
from ..robocasa_sources import read_model
from ..robocasa_shared.source_conversion import _metadata, _native_actions, _official_forward, _read_actions
from .binding import payload_paths


def write_source(execution, output):
    import h5py

    official = execution['official_source']
    directory = Path(official['directory']) / 'data'
    metadata = _metadata(directory, official['source'])
    modality = read_json(directory / 'meta/modality.json')
    mapping, forward, _ = _official_forward(Path(execution['runtime_root']))
    total = 0
    with h5py.File(output, 'x') as dataset:
        group = dataset.create_group('data')
        for key, value in metadata.items():
            if key != 'total':
                group.attrs[key] = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
        for row in execution['mimicgen_input']['selected_episodes']:
            key = row['source_episode']
            parquet, archive, xml, episode_meta = (directory / name for name in payload_paths(key))
            actions = _native_actions(_read_actions(parquet), modality, mapping, forward)
            states = load_arrays(archive)['states']
            if (len(actions) != row['samples'] or states.shape != (len(actions), row['state_width'])
                    or states.dtype != np.float64 or not np.isfinite(states).all()):
                raise ValueError('Public source dimensions differ: ' + key)
            demo = group.create_group(row['hdf5_demo'])
            demo.create_dataset('actions', data=actions)
            demo.create_dataset('states', data=states)
            demo.attrs.update(model_file=read_model(xml)[0], ep_meta=episode_meta.read_text(),
                              num_samples=len(actions), platform_source_episode=key)
            total += len(actions)
        group.attrs['total'] = total


def verify_annotations(raw, prepared, rows, interface):
    """Check the official annotation copy still describes the exact selected input."""
    import h5py

    with h5py.File(raw, 'r') as original, h5py.File(prepared, 'r') as annotated:
        keys = {r['hdf5_demo'] for r in rows}
        if set(annotated) != {'data'} or set(annotated['data']) != keys:
            raise ValueError('Official annotation changed the public source selection')
        for row in rows:
            key = row['hdf5_demo']
            before, after = original['data'][key], annotated['data'][key]
            info = after.get('datagen_info')
            if (info is None or info.attrs.get('env_interface_name') != interface
                    or info.attrs.get('env_interface_type') != 'robosuite'
                    or dict(before.attrs) != dict(after.attrs)
                    or any(not np.array_equal(before[field][:], after[field][:]) for field in ('states', 'actions'))):
                raise ValueError('Annotation changed source data or interface for ' + key)
