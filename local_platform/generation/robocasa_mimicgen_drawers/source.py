"""Lossless, simulation-free input conversion for the frozen G2.1 drawers.

Only the first ten retained episodes of the two reviewed registry sources are
accepted. Asset records bind paths and expected hashes here; native execution
separately verifies asset bytes. This module never changes the G1 converter.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import numpy as np

from .. import robocasa_registry_sources as registry
from local_platform.data_assets.dataset import atomic_json, load_arrays, read_json
from local_platform.native.content import canonical, digest, safe_path
from ..robocasa_shared.source_conversion import (
    SCHEMA, _array_record, _metadata, _native_actions, _official_forward, _read_actions,
)
from ..source_replay import checked_file, file_hash


# These are the frozen G2.1 identities, not an open-ended registry selection.
SOURCES = {
    'OpenDrawer': dict(
        id='robocasa-open-drawer-pretrain-20250819-registry-v1',
        sha256='c2d29d888d8dbff2523f21f2a9611498968d569df395bd5e7c5ebd0b36dee633',
        source_index_sha256='1fd0762f32f55552d9e183ab553e292d661bfae6bf39ce8e0a29b6d8aeb4574e',
        dataset_meta_sha256='16bd6d8b55241e10439c2529c10c48dab6b8215a72d63a8c6b9796de7f9794e7',
        episode_count=102),
    'CloseDrawer': dict(
        id='robocasa-close-drawer-pretrain-20250819-registry-v1',
        sha256='6905cfe14069b11a482defe0097dfd7359e5e53712f867ab5c18baff7d5018bf',
        source_index_sha256='c3bd347f0411615093a633016a8fb251757aafb772285789b2511c06aee6ecfe',
        dataset_meta_sha256='895ef9d89040b9568f7ec2ff21ac86f2d461851f557345b330d6b0814d83bd43',
        episode_count=110),
}
CONTROLLER_SHA256 = '05f9ab3ec0de7a59bb5500ccbe776561dcc186702f3bf855d3a0fef35fe7a8e9'
SOURCE_COUNT = 10
VERIFICATION_SCOPE = dict(
    source_files='metadata, modality, info and selected first ten episodes',
    source_index='complete frozen registry index digest',
    native_assets='resolved paths and recorded digests only; bytes verified by native runtime',
    archive_rehashed=False, all_retained_episodes_rechecked=False,
    native_asset_bytes_rechecked=False)


def _definition(task_id):
    if not isinstance(task_id, str) or task_id not in SOURCES:
        raise ValueError('Only the frozen OpenDrawer and CloseDrawer tasks are supported')
    expected = SOURCES[task_id]
    source = registry.definition(expected['id'])
    if (any(source.get(key) != value for key, value in expected.items())
            or source.get('task_id') != task_id or source.get('robot_id') != 'PandaOmron'
            or source.get('control_mode') != 'HYBRID_MOBILE_BASE_OSC_POSE'):
        raise ValueError('Drawer source differs from the frozen G2.1 identity')
    return source


def _selected_files(episodes):
    names = {'extras/dataset_meta.json', 'meta/modality.json', 'meta/info.json'}
    for index, episode in enumerate(episodes[:SOURCE_COUNT]):
        key = f'episode_{index:06d}'
        if (episode.get('key') != key or type(episode.get('steps')) is not int
                or episode['steps'] <= 0 or type(episode.get('state_width')) is not int
                or episode['state_width'] <= 0):
            raise ValueError('Drawer first-ten episode order or layout differs')
        names.update([f'data/chunk-000/{key}.parquet', f'extras/{key}/states.npz',
                      f'extras/{key}/model.xml.gz', f'extras/{key}/ep_meta.json'])
    return sorted(names)


def _drawer_metadata(data, source):
    meta = _metadata(data, source)
    kwargs = meta['env_args']['env_kwargs']
    if (meta.get('env') != source['task_id']
            or digest(kwargs['controller_configs']) != CONTROLLER_SHA256
            or kwargs.get('obj_instance_split') != 'pretrain'
            or kwargs.get('layout_ids') != -2 or kwargs.get('style_ids') != -2
            or read_json(data/'meta/info.json').get('fps') != 20):
        raise ValueError('Drawer metadata differs from the frozen task/controller binding')
    return meta


def source_identity(task_id, runtime_root, *, fresh=False):
    """Verify the frozen index and selected inputs without rehashing asset trees.

    The identity has the registry reader's semantic fields. ``episodes`` retains
    the full indexed pool for provenance, while validation and conversion are
    restricted to its frozen first ten. Asset records are not asset verification.
    """
    source = _definition(task_id)
    root = Path(runtime_root).resolve()
    directory = safe_path(root/'.local-data/source-replay', source['id'])
    manifest_path = safe_path(directory, 'manifest.json')
    manifest_sha256 = file_hash(manifest_path)
    manifest = read_json(manifest_path)
    index = manifest.get('index', {})
    if (manifest.get('schema_version') != 'robocasa-registry-source.v1'
            or manifest.get('source') != source
            or index.get('schema_version') != 'robocasa-registry-index.v1'
            or digest(index) != source['source_index_sha256']
            or index.get('bootstrap_assets_sha256') != source['bootstrap_assets_sha256']
            or len(index.get('episodes', [])) != source['episode_count']):
        raise ValueError('Drawer source manifest/index differs from the frozen registry')
    bootstrap_path = registry.BOOTSTRAP_DIRECTORY/source['bootstrap_manifest']
    if file_hash(bootstrap_path) != source['bootstrap_assets_sha256']:
        raise ValueError('Drawer bootstrap manifest differs from its recorded digest')
    data = safe_path(directory, 'data')
    files = {item['path']: item for item in index['files']}
    for relative in _selected_files(index['episodes']):
        if relative not in files:
            raise ValueError('Selected drawer input is not covered by the frozen index')
        checked_file(safe_path(data, relative), files[relative], fresh=fresh)
    if file_hash(data/'extras/dataset_meta.json') != source['dataset_meta_sha256']:
        raise ValueError('Drawer dataset metadata differs from the frozen identity')
    _drawer_metadata(data, source)
    for episode in index['episodes'][:SOURCE_COUNT]:
        metadata_path = data/'extras'/episode['key']/'ep_meta.json'
        metadata = read_json(metadata_path)
        if (not isinstance(metadata, dict) or not isinstance(metadata.get('object_cfgs'), list)
                or not isinstance(metadata.get('fixture_refs'), dict)
                or not metadata['fixture_refs']
                or metadata['fixture_refs'] != episode['fixture_refs']
                or file_hash(metadata_path) != episode['metadata_sha256']):
            raise ValueError('Drawer episode metadata differs from the frozen source')
    # Preserve the registry's binding digest without claiming to validate bytes.
    bindings = [dict(path=item['path'],
                     resolved_path=str(registry.resource_path(item['path'], root).resolve(strict=True)),
                     sha256=item['sha256']) for item in index['assets']]
    if file_hash(manifest_path) != manifest_sha256:
        raise ValueError('Drawer source manifest changed during verification')
    return dict(source=source, directory=str(directory), episodes=index['episodes'],
                source_index_sha256=source['source_index_sha256'],
                bootstrap_assets_sha256=source['bootstrap_assets_sha256'],
                asset_bindings_sha256=digest(bindings), manifest_sha256=manifest_sha256,
                verification_scope=dict(VERIFICATION_SCOPE))


def prepare_input(runtime_root, *, task_id, n=10, output_directory=None):
    """Create source.hdf5/provenance.json for exactly the frozen first ten demos.

    Values and metadata are preserved; the official pure permutation supplies a
    bitwise action round trip. No mask, segmentation or datagen_info is invented.
    Existing destinations are refused, and failed staging artifacts are removed.
    """
    import h5py

    source = _definition(task_id)
    if type(n) is not int or n != SOURCE_COUNT:
        raise ValueError('Drawer input requires exactly the frozen first ten episodes')
    root = Path(runtime_root).resolve()
    destination = (Path(output_directory) if output_directory is not None else
                   root/'.local-data/generation-inputs/robocasa-mimicgen-drawers'/f'{source["id"]}-first10')
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('MimicGen input destination already exists: '+str(destination))
    if any(parent.is_symlink() for parent in destination.parents):
        raise ValueError('MimicGen input destination cannot traverse symlinks')
    if destination.resolve().is_relative_to((root/'.local-data/source-replay').resolve()):
        raise ValueError('MimicGen input must not be written inside official sources')
    fixed = source_identity(task_id, root, fresh=True)
    selected = fixed['episodes'][:n]
    data = Path(fixed['directory'])/'data'
    meta = _drawer_metadata(data, source)
    modality = read_json(data/'meta/modality.json')
    mapping, forward, helper_identity = _official_forward(root)
    manifest_path = Path(fixed['directory'])/'manifest.json'
    files = {item['path']: item for item in read_json(manifest_path)['index']['files']}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.preparing-mimicgen-drawers-', dir=destination.parent))
    provenance = dict(schema_version=SCHEMA, task_id=task_id, source_id=source['id'],
        classification='platform_adapted_official_lerobot_input', original_published_hdf5=False,
        source_identity=fixed, official_forward=helper_identity,
        selection=dict(filter_key=None, n=n, ordering='retained LeRobot episode index'),
        original_hdf5_demo_names_recoverable=False, original_hdf5_masks_recoverable=False,
        datagen_info_present=False, simulation_performed=False,
        verification_scope=dict(VERIFICATION_SCOPE), original_dataset_metadata=meta,
        selected_episodes=[])
    try:
        hdf5 = temporary/'source.hdf5'
        with h5py.File(hdf5, 'x') as out:
            group = out.create_group('data')
            for key, value in meta.items():
                if key != 'total':
                    group.attrs[key] = (json.dumps(value, ensure_ascii=False, allow_nan=False)
                                        if isinstance(value, (dict, list)) else value)
            total = 0
            for index, episode in enumerate(selected):
                key = episode['key']
                episode_path = data/'extras'/key
                raw = _read_actions(data/'data/chunk-000'/f'{key}.parquet')
                actions = _native_actions(raw, modality, mapping, forward)
                values = load_arrays(episode_path/'states.npz')
                if set(values) != {'states'}:
                    raise ValueError('Source state archive has unexpected fields')
                states = values['states']
                if (states.dtype != np.dtype('float64') or states.ndim != 2
                        or states.shape != (len(actions), episode['state_width'])
                        or len(actions) != episode['steps'] or not np.isfinite(states).all()):
                    raise ValueError('Source states differ from the retained float64 layout')
                model, _ = registry.read_model(episode_path/'model.xml.gz')
                ep_meta_path = episode_path/'ep_meta.json'
                canonical(read_json(ep_meta_path))
                ep_text = ep_meta_path.read_text(encoding='utf-8')
                label = f'demo_{index}'
                demo = group.create_group(label)
                demo.create_dataset('states', data=states)
                demo.create_dataset('actions', data=actions)
                demo.attrs['num_samples'] = len(actions)
                demo.attrs['model_file'] = model
                demo.attrs['ep_meta'] = ep_text
                demo.attrs['platform_source_episode'] = key
                provenance['selected_episodes'].append(dict(
                    hdf5_demo=label, source_episode=key, samples=len(actions),
                    actions=_array_record(actions), retained_lerobot_actions=_array_record(raw),
                    states=_array_record(states), model_sha256=hashlib.sha256(model.encode()).hexdigest(),
                    ep_meta_sha256=hashlib.sha256(ep_text.encode()).hexdigest(),
                    official_forward_roundtrip_bitwise=True))
                total += len(actions)
            group.attrs['total'] = total
            out.attrs['platform_input_schema'] = SCHEMA
            out.attrs['platform_task_id'] = task_id
            out.attrs['platform_source_identity_sha256'] = digest(fixed)
        for relative in _selected_files(selected):
            checked_file(safe_path(data, relative), files[relative], fresh=True)
        if file_hash(manifest_path) != fixed['manifest_sha256']:
            raise ValueError('Official source manifest changed during conversion')
        provenance.update(hdf5_path=str(destination/'source.hdf5'),
            provenance_path=str(destination/'provenance.json'), sha256=file_hash(hdf5),
            size_bytes=hdf5.stat().st_size, total_samples=total)
        atomic_json(temporary/'provenance.json', provenance)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('MimicGen input destination appeared during conversion')
        temporary.rename(destination)
        return provenance
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
