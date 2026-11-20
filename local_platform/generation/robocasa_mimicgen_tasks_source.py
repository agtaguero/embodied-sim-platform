"""Task-configured, lossless official inputs without simulator imports.

Definitions and asset manifests are independent per task. The existing frozen
source registries are read only; reusable pure array/XML helpers keep the same
conversion semantics. Installing a source validates its complete retained pool;
input conversion rechecks the frozen selection and complete index digest.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

import numpy as np

from local_platform.data_assets.dataset import atomic_json, load_arrays, read_json
from local_platform.native.content import canonical, digest, safe_path
from .robocasa_shared.source_conversion import (
    SCHEMA, _array_record, _metadata, _native_actions, _official_forward, _read_actions,
)
from .robocasa_registry_sources import resource_path
from .robocasa_sources import asset_logical_path, asset_path, read_model, relative_path
from .source_replay import checked_file, file_hash

TASK_DIRECTORY = Path(__file__).resolve().parents[2]/'config/generation/robocasa-mimicgen-tasks'
SOURCE_COUNT = 10
VERIFICATION_SCOPE = dict(
    source_files='metadata, modality, info and frozen first ten episodes',
    source_index='complete retained source index digest; videos not installed',
    native_assets='resolved paths and recorded digests; native runtime verifies bytes',
    archive_rehashed=False, all_retained_episodes_rechecked=False,
    native_asset_bytes_rechecked=False)


def load_task_definition(task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9]+', task_id):
        raise ValueError('Invalid configured MimicGen task')
    path = TASK_DIRECTORY/(task_id+'.json')
    if not path.is_file() or path.is_symlink():
        raise ValueError('Unknown configured MimicGen task')
    value = read_json(path)
    if (value.get('schema_version') != 'robocasa-mimicgen-task.v1'
            or value.get('task_id') != task_id or value.get('official_task_name') != task_id):
        raise ValueError('Invalid MimicGen task configuration')
    return value


def definition(task_id):
    """Return only the source binding, independent of mutable runtime fields."""
    source = load_task_definition(task_id).get('source')
    if (not isinstance(source, dict) or source.get('task_id') != task_id
            or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', source.get('id', ''))
            or source.get('benchmark_id') != 'robocasa' or source.get('robot_id') != 'PandaOmron'
            or source.get('control_mode') != 'HYBRID_MOBILE_BASE_OSC_POSE'
            or source.get('method') != 'SOURCE_REPLAY'
            or source.get('bootstrap_manifest') != f'assets/{task_id}.json'
            or type(source.get('episode_count')) is not int or not 10 <= source['episode_count'] <= 10000
            or type(source.get('size_bytes')) is not int or not 0 < source['size_bytes'] <= 4*1024**3
            or source.get('native_action_permutation') != [5,6,7,8,9,10,11,0,1,2,3,4]
            or source.get('frozen_selected_episode_keys') != [f'episode_{i:06d}' for i in range(10)]):
        raise ValueError('Invalid configured MimicGen source binding')
    for key in ('sha256', 'source_index_sha256', 'bootstrap_assets_sha256', 'dataset_meta_sha256',
                'info_sha256', 'modality_sha256', 'controller_sha256'):
        if not isinstance(source.get(key), str) or not re.fullmatch(r'[0-9a-f]{64}', source[key]):
            raise ValueError('Invalid configured source digest: '+key)
    return source


def bootstrap_assets(source, runtime_root, *, fresh=False):
    path = safe_path(TASK_DIRECTORY, source['bootstrap_manifest'])
    if file_hash(path) != source['bootstrap_assets_sha256']:
        raise ValueError('Task bootstrap manifest differs')
    value = read_json(path)
    if (value.get('schema_version') != 'robocasa-mimicgen-task-bootstrap.v1'
            or value.get('task_id') != source['task_id']
            or value.get('source_archive_sha256') != source['sha256']
            or value.get('source_episode_count') != source['episode_count']):
        raise ValueError('Task bootstrap binding differs')
    resources, seen = value.get('resources'), set()
    if not isinstance(resources, list) or not 0 < len(resources) <= 20000:
        raise ValueError('Invalid task bootstrap resources')
    for item in resources:
        if not isinstance(item, dict) or set(item) != {'path', 'size_bytes', 'sha256'}:
            raise ValueError('Invalid task bootstrap resource')
        name = item['path']
        if (not isinstance(name, str) or name in seen or type(item['size_bytes']) is not int
                or not 0 < item['size_bytes'] <= 256*1024**2
                or not isinstance(item['sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', item['sha256'])):
            raise ValueError('Invalid or duplicate task bootstrap record')
        asset = resource_path(name, runtime_root)
        if fresh:
            checked_file(asset.resolve(strict=True), item, fresh=True)
        seen.add(name)
    if resources != sorted(resources, key=lambda item: item['path']):
        raise ValueError('Task bootstrap records must be sorted')
    return resources


def _selected_files(episodes, source):
    selected = episodes[:SOURCE_COUNT]
    if [e.get('key') for e in selected] != source['frozen_selected_episode_keys']:
        raise ValueError('Frozen first ten source episode order differs')
    names = {'extras/dataset_meta.json', 'meta/modality.json', 'meta/info.json'}
    for episode in selected:
        if (type(episode.get('steps')) is not int or episode['steps'] <= 0
                or type(episode.get('state_width')) is not int or episode['state_width'] <= 0):
            raise ValueError('Invalid selected episode layout')
        key = episode['key']
        names.update([f'data/chunk-000/{key}.parquet', f'extras/{key}/states.npz',
                      f'extras/{key}/model.xml.gz', f'extras/{key}/ep_meta.json'])
    return sorted(names)


def _task_metadata(data, source):
    meta = _metadata(data, source)
    kwargs = meta['env_args']['env_kwargs']
    if (meta.get('env') != source['task_id'] or 'gripper_types' in kwargs
            or digest(kwargs['controller_configs']) != source['controller_sha256']
            or kwargs.get('obj_instance_split') != 'pretrain'
            or kwargs.get('layout_ids') != -2 or kwargs.get('style_ids') != -2
            or read_json(data/'meta/info.json').get('fps') != 20):
        raise ValueError('Source task/controller/default gripper metadata differs')
    for name, key in [('extras/dataset_meta.json', 'dataset_meta_sha256'),
                      ('meta/info.json', 'info_sha256'), ('meta/modality.json', 'modality_sha256')]:
        if file_hash(data/name) != source[key]:
            raise ValueError('Frozen source metadata differs: '+name)
    return meta


def _payload(data, episode, modality, mapping, forward):
    key = episode['key']
    directory = data/'extras'/key
    raw = _read_actions(data/'data/chunk-000'/f'{key}.parquet')
    actions = _native_actions(raw, modality, mapping, forward)
    values = load_arrays(directory/'states.npz')
    if set(values) != {'states'}:
        raise ValueError('Source state archive has unexpected fields')
    states = values['states']
    if (states.dtype != np.dtype('float64') or states.ndim != 2 or not states.shape[1]
            or len(states) != len(actions) or not np.isfinite(states).all()):
        raise ValueError('Source states require finite float64 T by state-width values')
    model, tree = read_model(directory/'model.xml.gz')
    metadata = read_json(directory/'ep_meta.json')
    refs = metadata.get('fixture_refs')
    if (not isinstance(metadata.get('object_cfgs'), list) or not isinstance(refs, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k,v in refs.items())):
        raise ValueError('Invalid source episode metadata or fixture references')
    if not refs:
        # The released stand-mixer placement episodes identify the bowl through object_cfgs.
        task = read_json(data/'extras/dataset_meta.json')['env']
        if task != 'PickPlaceCounterToStandMixer' or not metadata['object_cfgs']:
            raise ValueError('Missing official source fixture references')
    canonical(metadata)
    return raw, actions, states, model, tree, metadata


def build_index(data, runtime_root, source):
    return index_source(data, runtime_root, source, _payload)


def source_identity(task_id, runtime_root, *, fresh=False):
    source = definition(task_id)
    root = Path(runtime_root).resolve()
    directory = safe_path(root/'.local-data/source-replay', source['id'])
    manifest_path = safe_path(directory, 'manifest.json')
    manifest_hash = file_hash(manifest_path)
    manifest = read_json(manifest_path)
    index = manifest.get('index', {})
    if (manifest.get('schema_version') != 'robocasa-registry-source.v1'
            or manifest.get('source') != source or index.get('schema_version') != 'robocasa-registry-index.v1'
            or digest(index) != source['source_index_sha256']
            or index.get('bootstrap_assets_sha256') != source['bootstrap_assets_sha256']
            or len(index.get('episodes', [])) != source['episode_count']):
        raise ValueError('Source manifest/index differs from configured identity')
    resources = bootstrap_assets(source, root)
    if index.get('assets') != resources:
        raise ValueError('Source index resources differ from bootstrap subset')
    files = {item['path']: item for item in index['files']}
    data = safe_path(directory, 'data')
    for name in _selected_files(index['episodes'], source):
        if name not in files:
            raise ValueError('Selected input is not covered by frozen index')
        checked_file(safe_path(data, name), files[name], fresh=fresh)
    _task_metadata(data, source)
    for episode in index['episodes'][:SOURCE_COUNT]:
        path = data/'extras'/episode['key']/'ep_meta.json'
        metadata = read_json(path)
        if (not isinstance(metadata.get('object_cfgs'), list)
                or metadata.get('fixture_refs') != episode['fixture_refs']
                or file_hash(path) != episode['metadata_sha256']):
            raise ValueError('Selected episode metadata differs')
    bindings = [dict(path=item['path'], sha256=item['sha256'],
                     resolved_path=str(resource_path(item['path'], root).resolve(strict=True)))
                for item in resources]
    if file_hash(manifest_path) != manifest_hash:
        raise ValueError('Source manifest changed during verification')
    return dict(source=source, directory=str(directory), episodes=index['episodes'],
                source_index_sha256=source['source_index_sha256'],
                bootstrap_assets_sha256=source['bootstrap_assets_sha256'],
                asset_bindings_sha256=digest(bindings), manifest_sha256=manifest_hash,
                verification_scope=dict(VERIFICATION_SCOPE))


def install_source(task_id, runtime_root, archive_path):
    """Explicit offline installation; all retained payloads must match the index."""
    source, root = definition(task_id), Path(runtime_root).resolve()
    destination = safe_path(root/'.local-data/source-replay', source['id'])
    if destination.exists():
        current = source_identity(task_id, root, fresh=True)
        if digest(build_index(destination/'data', root, source)) != source['source_index_sha256']:
            raise ValueError('Existing complete source differs')
        return current
    checked_file(Path(archive_path), source, fresh=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.preparing-mimicgen-source-', dir=destination.parent))
    try:
        data = staging/'data'
        data.mkdir()
        seen, total = set(), 0
        with tarfile.open(archive_path, 'r:') as archive:
            for entry in archive.getmembers():
                relative = relative_path(entry.name)
                if entry.name in seen or not (entry.isfile() or entry.isdir()):
                    raise ValueError('Source archive has duplicate or nonregular entries')
                seen.add(entry.name)
                total += entry.size
                if total > source['size_bytes']:
                    raise ValueError('Source archive exceeds fixed byte budget')
                if (entry.isdir() or len(relative.parts) < 3 or relative.parts[0] != 'lerobot'
                        or relative.parts[1] not in {'meta', 'extras', 'data'}):
                    continue
                target = data.joinpath(*relative.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(entry) as incoming, target.open('xb') as outgoing:
                    shutil.copyfileobj(incoming, outgoing, 1024**2)
        index = build_index(data, root, source)
        if digest(index) != source['source_index_sha256']:
            raise ValueError('Installed source differs from frozen complete index')
        atomic_json(staging/'manifest.json', dict(schema_version='robocasa-registry-source.v1',
                                                source=source, index=index))
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('Source destination appeared during installation')
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return source_identity(task_id, root, fresh=True)


def prepare_input(runtime_root, *, task_id, n=10, output_directory=None):
    return convert_input(runtime_root, definition(task_id), _payload,
                         n=n, output_directory=output_directory)


def index_source(data, runtime_root, source, payload):
    """Validate every retained action/state/model and official action round trip."""
    data, root = Path(data), Path(runtime_root)
    meta = _task_metadata(data, source)
    resources = bootstrap_assets(source, root, fresh=True)
    assets = {r['path']: r for r in resources}
    files, episodes = [], []
    for path in sorted(data.rglob('*')):
        if path.is_symlink():
            raise ValueError('Source contains a symlink')
        if path.is_file():
            files.append(dict(path=path.relative_to(data).as_posix(), size_bytes=path.stat().st_size,
                              sha256=file_hash(path)))
    modality = read_json(data/'meta/modality.json')
    mapping, forward, _ = _official_forward(root)
    for number, directory in enumerate(sorted((data/'extras').glob('episode_*'))):
        if directory.name != f'episode_{number:06d}':
            raise ValueError('Complete source episode order differs')
        episode = dict(key=directory.name)
        raw, actions, states, model, tree, metadata = payload(data, episode, modality, mapping, forward)
        references = [n.get('file') for n in tree.iter() if n.get('file')]
        references.extend(c['info']['mjcf_path'] for c in metadata['object_cfgs'])
        for name in references:
            relative = os.path.normpath(asset_logical_path(asset_path(name, root), root))
            if relative not in assets:
                raise ValueError('Source resource is outside the frozen bootstrap subset: '+relative)
        episodes.append(dict(key=directory.name, steps=len(actions), state_width=states.shape[1],
                             fixture_refs=metadata['fixture_refs'],
                             metadata_sha256=file_hash(directory/'ep_meta.json')))
    if len(episodes) != source['episode_count'] or sum(e['steps'] for e in episodes) != meta['total']:
        raise ValueError('Complete source episode/sample count differs')
    _selected_files(episodes, source)
    return dict(schema_version='robocasa-registry-index.v1', files=files, episodes=episodes,
                assets=resources, bootstrap_assets_sha256=source['bootstrap_assets_sha256'])


def convert_input(runtime_root, source, payload, *, n=10, output_directory=None, conversion=None):
    """Write exactly first ten demos, preserving float64 values and raw metadata."""
    import h5py

    task_id = source['task_id']
    if type(n) is not int or n != SOURCE_COUNT:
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
    fixed = source_identity(task_id, root, fresh=True)
    selected, data = fixed['episodes'][:n], Path(fixed['directory'])/'data'
    meta, modality = _task_metadata(data, source), read_json(data/'meta/modality.json')
    mapping, forward, helper = _official_forward(root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.preparing-mimicgen-task-', dir=destination.parent))
    provenance = dict(schema_version=SCHEMA, task_id=task_id, source_id=source['id'],
        classification='platform_adapted_official_lerobot_input', original_published_hdf5=False,
        source_identity=fixed, official_forward=helper,
        selection=dict(filter_key=None, n=n, ordering='retained LeRobot episode index'),
        original_hdf5_demo_names_recoverable=False, original_hdf5_masks_recoverable=False,
        datagen_info_present=False, simulation_performed=False,
        verification_scope=dict(VERIFICATION_SCOPE), original_dataset_metadata=meta, selected_episodes=[])
    if conversion is not None:
        provenance['platform_conversion'] = conversion
    try:
        hdf5 = temporary/'source.hdf5'
        with h5py.File(hdf5, 'x') as out:
            group = out.create_group('data')
            for key, value in meta.items():
                if key != 'total':
                    group.attrs[key] = json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (dict, list)) else value
            total = 0
            for i, episode in enumerate(selected):
                raw, actions, states, model, _, _ = payload(data, episode, modality, mapping, forward)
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
                    samples=len(actions), actions=_array_record(actions), retained_lerobot_actions=_array_record(raw),
                    states=_array_record(states), model_sha256=hashlib.sha256(model.encode()).hexdigest(),
                    ep_meta_sha256=hashlib.sha256(ep_text.encode()).hexdigest(), official_forward_roundtrip_bitwise=True))
                total += len(actions)
            group.attrs['total'] = total
            out.attrs.update(platform_input_schema=SCHEMA, platform_task_id=task_id,
                             platform_source_identity_sha256=digest(fixed))
        if source_identity(task_id, root, fresh=True) != fixed:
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
