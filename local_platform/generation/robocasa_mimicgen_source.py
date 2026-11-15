"""Lossless transfer of retained official LeRobot fields into MimicGen input.

This does not recreate the original published HDF5, its demo names, or its masks.
No simulator runs here; official prepare_src_dataset must supply datagen_info.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import numpy as np

from . import robocasa_sources
from local_platform.data_assets.dataset import atomic_json, canonical, digest, load_arrays, read_json
from .source_replay import checked_file, file_hash
from local_platform.runners.robocasa import verified_source

SOURCE_ID = 'robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2'
SCHEMA = 'robocasa-mimicgen-input.v1'
HELPER = 'robocasa/utils/lerobot_utils.py'


def _official_forward(runtime_root):
    """Load just the pinned pure permutation, without importing the simulator."""
    source = Path(runtime_root) / '.runtimes/sources/robocasa-source'
    identity = verified_source('robocasa', source)
    path = source / HELPER
    raw = path.read_bytes()
    tree = ast.parse(raw, filename=str(path))
    mapping = None
    function = None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name)
                and t.id == 'ACTION_KEY_ORDERING_HDF5' for t in node.targets)):
            mapping = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name == 'reorder_hdf5_action':
            function = node
    if mapping is None or function is None:
        raise ValueError('Pinned official action conversion helper is missing')
    # The clean frozen repository check above binds this trusted pure function.
    # Avoid running lerobot_utils module imports (including renderer dependencies).
    namespace = {'np': np, 'ACTION_KEY_ORDERING_HDF5': mapping}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
    return mapping, namespace['reorder_hdf5_action'], dict(
        source=identity, path=HELPER, sha256=hashlib.sha256(raw).hexdigest())


def _native_actions(raw, modality, mapping, forward):
    if (not isinstance(raw, np.ndarray) or raw.dtype != np.dtype('float64')
            or raw.ndim != 2 or raw.shape[1] != 12 or not len(raw)
            or not np.isfinite(raw).all()):
        raise ValueError('Source actions require finite float64 T by 12 values')
    info = modality.get('action')
    if not isinstance(info, dict) or set(info) != set(mapping):
        raise ValueError('Source action modality differs from the official mapping')
    native = np.empty_like(raw)
    source_columns, native_columns = [], []
    for key, (start, end) in mapping.items():
        item = info[key]
        lo, hi = item.get('start'), item.get('end')
        if (item.get('original_key') != 'action' or type(lo) is not int
                or type(hi) is not int or not 0 <= lo < hi <= 12
                or not 0 <= start < end <= 12 or hi-lo != end-start):
            raise ValueError('Source action modality has an invalid slice')
        source_columns.extend(range(lo, hi))
        native_columns.extend(range(start, end))
        native[:, start:end] = raw[:, lo:hi]
    if sorted(source_columns) != list(range(12)) or sorted(native_columns) != list(range(12)):
        raise ValueError('Source action modality must be a bijective permutation')
    roundtrip = forward(native, modality)
    if (roundtrip.dtype != raw.dtype or roundtrip.shape != raw.shape
            or roundtrip.tobytes() != raw.tobytes()):
        raise ValueError('Official forward action conversion is not bitwise reversible')
    return np.ascontiguousarray(native)


def _read_actions(path):
    import pyarrow.parquet as pq

    column = pq.read_table(path, columns=['action'])['action'].combine_chunks()
    if column.null_count or column.values.null_count:
        raise ValueError('Source actions contain null values')
    return np.asarray(column.values.to_numpy(zero_copy_only=False)).reshape(len(column), -1)


def _metadata(data, source):
    meta = read_json(data/'extras/dataset_meta.json')
    env = meta.get('env_args')
    if not isinstance(env, dict) or not isinstance(env.get('env_kwargs'), dict):
        raise ValueError('Source env_args are missing or invalid')
    kwargs = env['env_kwargs']
    controller = kwargs.get('controller_configs', {})
    if (env.get('env_name') != source['task_id'] or env.get('type') != 1
            or kwargs.get('env_name') != source['task_id']
            or kwargs.get('robots') != source['robot_id']
            or controller.get('type') != 'HYBRID_MOBILE_BASE'
            or controller.get('body_parts', {}).get('right', {}).get('type') != 'OSC_POSE'):
        raise ValueError('Source task, robot or controller differs from fixed registry')
    for key, value in source['source_collection_versions'].items():
        if meta.get(key) != value:
            raise ValueError('Source collection version differs: '+key)
    if type(meta.get('total')) is not int or meta['total'] <= 0:
        raise ValueError('Source sample count is invalid')
    return meta


def _array_record(value):
    return dict(dtype=value.dtype.str, shape=list(value.shape),
                sha256=hashlib.sha256(value.tobytes()).hexdigest())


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
