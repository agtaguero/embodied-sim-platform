"""Fixed, data-only RoboCasa source archives and reviewed asset closures."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import tarfile
import tempfile
import xml.etree.ElementTree as ET

from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest
from .source_replay import checked_file, file_hash
from .robocasa_sources import asset_path, asset_logical_path, manifest_asset_path, read_model, relative_path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / 'config/generation/robocasa-registry-sources.json'
BOOTSTRAP_DIRECTORY = ROOT / 'config/generation/robocasa-registry-assets'
ASSET_PREFIXES = ('.runtimes/robocasa-source/robocasa/models/assets/',
                  '.runtimes/robocasa-robosuite-source/robosuite/models/assets/')
RESOURCE_SUFFIXES = {'.xml', '.yaml', '.obj', '.stl', '.png', '.jpg', '.jpeg', '.mtl'}


def definitions():
    value = read_json(REGISTRY)
    if value.get('schema_version') != 'robocasa-source-registry.v1' or not isinstance(value.get('sources'), list):
        raise ValueError('Invalid RoboCasa source registry')
    ids, tasks = set(), set()
    for source in value['sources']:
        if (not isinstance(source, dict)
                or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', source.get('id', ''))
                or not re.fullmatch(r'[A-Za-z][A-Za-z0-9]+', source.get('task_id', ''))
                or source.get('benchmark_id') != 'robocasa'
                or source.get('robot_id') != 'PandaOmron'
                or source.get('control_mode') != 'HYBRID_MOBILE_BASE_OSC_POSE'
                or source.get('method') != 'SOURCE_REPLAY'
                or source['id'] in ids or source['task_id'] in tasks
                or source.get('bootstrap_manifest') != source['id']+'.json'
                or type(source.get('episode_count')) is not int or not 0 < source['episode_count'] <= 10000
                or type(source.get('size_bytes')) is not int or not 0 < source['size_bytes'] <= 4*1024**3
                or source.get('native_action_permutation') != [5,6,7,8,9,10,11,0,1,2,3,4]):
            raise ValueError('Invalid or duplicate fixed RoboCasa source')
        for key in ('sha256', 'source_index_sha256', 'bootstrap_assets_sha256', 'dataset_meta_sha256'):
            if not re.fullmatch(r'[0-9a-f]{64}', source.get(key, '')):
                raise ValueError('Invalid fixed RoboCasa source digest')
        ids.add(source['id']); tasks.add(source['task_id'])
    return value['sources']


def definition(source_id):
    for source in definitions():
        if source['id'] == source_id:
            return source
    raise ValueError('Unregistered RoboCasa source')


def resource_path(name, runtime_root):
    relative = relative_path(name)
    if (str(relative) != name or not name.startswith(ASSET_PREFIXES)
            or relative.suffix.lower() not in RESOURCE_SUFFIXES):
        raise ValueError('Invalid bootstrap asset path')
    return manifest_asset_path(name, runtime_root)


def semantic_assets(source, runtime_root, *, fresh=False):
    """Verify the selected source's full static bootstrap resource closure.

    Each manifest covers every source episode. It includes XML/YAML semantics
    and the meshes/textures referenced by the first native model construction.
    The manifest and selected record are execution inputs; unrelated registry
    additions do not alter an existing recipe's execution identity.
    """
    name = source['bootstrap_manifest']
    if name != source['id']+'.json' or Path(name).name != name:
        raise ValueError('Invalid selected bootstrap manifest')
    raw = (BOOTSTRAP_DIRECTORY/name).read_bytes()
    if len(raw) > 4*1024**2 or hashlib.sha256(raw).hexdigest() != source['bootstrap_assets_sha256']:
        raise ValueError('Selected bootstrap resource manifest differs')
    value = json.loads(raw)
    if (value.get('schema_version') != 'robocasa-registry-bootstrap.v1'
            or value.get('task_id') != source['task_id']
            or value.get('source_archive_sha256') != source['sha256']
            or value.get('source_episode_count') != source['episode_count']
            or not isinstance(value.get('resources'), list)
            or not 0 < len(value['resources']) <= 20000):
        raise ValueError('Invalid selected RoboCasa bootstrap resource manifest')
    resources, seen = [], set()
    for item in value['resources']:
        if not isinstance(item, dict) or set(item) != {'path', 'size_bytes', 'sha256'}:
            raise ValueError('Invalid bootstrap resource record')
        name = item['path']
        if not isinstance(name, str):
            raise ValueError('Invalid bootstrap resource path')
        path = resource_path(name, runtime_root)
        relative = Path(name)
        if (name in seen or type(item['size_bytes']) is not int
                or not 0 < item['size_bytes'] <= 256*1024**2
                or not isinstance(item['sha256'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', item['sha256'])):
            raise ValueError('Invalid or duplicate bootstrap resource')
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=fresh)
        if fresh and relative.suffix in {'.xml', '.yaml'}:
            data = resolved.read_bytes()
            if (hashlib.sha256(data).hexdigest() != item['sha256']
                    or path.resolve(strict=True) != resolved):
                raise ValueError('Bootstrap resource changed during parsing')
            if relative.suffix == '.xml':
                if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
                    raise ValueError('Bootstrap XML cannot contain declarations')
                tree = ET.fromstring(data)
                if tree.tag != 'mujoco' or tree.findall('.//include') or tree.findall('.//plugin'):
                    raise ValueError('Bootstrap XML cannot load extra XML or plugins')
            elif relative.suffix == '.yaml':
                # These fixed scene registries use block mappings, with no
                # tags, anchors or aliases. Reject those syntax extensions
                # before invoking the runtime's data-only YAML loader.
                text = data.decode('utf-8')
                lines = [line.strip() for line in text.splitlines()
                         if line.strip() and not line.lstrip().startswith('#')]
                if (not lines or lines[0].startswith(('[', '-', '{'))
                        or any(token in text for token in ('!!', '!<', '&', '*'))):
                    raise ValueError('Bootstrap YAML must be a plain data mapping without tags or aliases')
                import yaml
                try:
                    parsed = yaml.safe_load(data)
                except yaml.YAMLError as exc:
                    raise ValueError('Invalid bootstrap YAML data') from exc
                if not isinstance(parsed, dict):
                    raise ValueError('Bootstrap YAML must be a data mapping')
        resources.append(dict(item))
        seen.add(name)
    if not resources or resources != sorted(resources, key=lambda item: item['path']):
        raise ValueError('Bootstrap resources must be a nonempty sorted fixed list')
    return resources, hashlib.sha256(raw).hexdigest()


def build_index(directory, runtime_root, source):
    """CPU structural validation with original float64 commands and finite states."""
    import numpy as np
    import pyarrow.parquet as pq
    directory, root = Path(directory), Path(runtime_root)
    resources, semantic_sha256 = semantic_assets(source, root, fresh=True)
    files, assets, episodes = [], {item['path']: item for item in resources}, []
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError('Source archive extraction contains a symlink')
        if path.is_file():
            files.append(dict(path=path.relative_to(directory).as_posix(),
                              size_bytes=path.stat().st_size, sha256=file_hash(path)))
    for ep in sorted((directory / 'extras').glob('episode_*')):
        number = int(ep.name.removeprefix('episode_'))
        table = pq.read_table(directory/'data/chunk-000'/f'episode_{number:06d}.parquet', columns=['action'])
        column = table['action'].combine_chunks()
        actions = np.asarray(column.values.to_numpy(zero_copy_only=False)).reshape(len(column), -1)
        with np.load(ep/'states.npz', allow_pickle=False) as value:
            if value.files != ['states']:
                raise ValueError('Unexpected source state fields')
            states = value['states']
        if (actions.dtype != np.float64 or actions.shape != (len(actions), 12) or not len(actions)
                or states.dtype != np.float64 or states.ndim != 2 or len(states) != len(actions)
                or not np.isfinite(actions).all() or not np.isfinite(states).all()):
            raise ValueError('Invalid original RoboCasa action/state layout')
        _, tree = read_model(ep/'model.xml.gz')
        paths = [node.get('file') for node in tree.iter() if node.get('file')]
        metadata = read_json(ep/'ep_meta.json')
        paths.extend(cfg['info']['mjcf_path'] for cfg in metadata['object_cfgs'])
        for value in paths:
            path = Path(os.path.normpath(asset_path(value, root)))
            relative = asset_logical_path(path, root)
            if relative not in assets:
                if not path.is_file():
                    raise ValueError('Missing reviewed native source asset: '+str(path))
                assets[relative] = dict(path=relative, size_bytes=path.stat().st_size, sha256=file_hash(path))
        refs = metadata.get('fixture_refs')
        if not isinstance(refs, dict) or not refs or not all(isinstance(k,str) and isinstance(v,str) for k,v in refs.items()):
            raise ValueError('Missing original fixture references')
        episodes.append(dict(key=ep.name, steps=len(actions), state_width=states.shape[1],
                             fixture_refs=refs, metadata_sha256=file_hash(ep/'ep_meta.json')))
    if len(episodes) != source['episode_count']:
        raise ValueError('Source episode count differs')
    if file_hash(directory/'extras/dataset_meta.json') != source['dataset_meta_sha256']:
        raise ValueError('Source environment metadata differs')
    return dict(schema_version='robocasa-registry-index.v1', files=files,
                bootstrap_assets_sha256=semantic_sha256,
                assets=sorted(assets.values(), key=lambda item:item['path']), episodes=episodes)


def source_identity(source_id, runtime_root, *, fresh=False):
    source, root = definition(source_id), Path(runtime_root)
    directory = root/'.local-data/source-replay'/source_id
    if directory.is_symlink() or not (directory/'manifest.json').is_file():
        raise ValueError('RoboCasa 官方示范尚未准备：'+source_id)
    manifest = read_json(directory/'manifest.json')
    index = manifest.get('index', {})
    resources, semantic_sha256 = semantic_assets(source, root, fresh=fresh)
    if (manifest.get('source') != source or digest(index) != source['source_index_sha256']
            or semantic_sha256 != source['bootstrap_assets_sha256']
            or index.get('bootstrap_assets_sha256') != semantic_sha256
            or index.get('schema_version') != 'robocasa-registry-index.v1'
            or len(index.get('episodes', [])) != source['episode_count']):
        raise ValueError('RoboCasa source index differs from the reviewed fixed registry')
    for item in index['files']:
        checked_file(directory/'data'/Path(*relative_path(item['path']).parts), item, fresh=fresh)
    asset_bindings = []
    for item in index['assets']:
        path = resource_path(item['path'], root)
        # Existing runtime asset links are intentional. Verify the final target
        # bytes and include the resolved target in every frozen execution plan.
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=fresh)
        if path.resolve(strict=True) != resolved:
            raise ValueError('Native asset target changed during verification')
        asset_bindings.append(dict(path=item['path'], resolved_path=str(resolved), sha256=item['sha256']))
    if fresh and build_index(directory/'data', root, source) != index:
        raise ValueError('RoboCasa source bytes, episode layout or assets changed')
    return dict(source=source, directory=str(directory), episodes=index['episodes'],
                source_index_sha256=source['source_index_sha256'],
                bootstrap_assets_sha256=semantic_sha256,
                asset_bindings_sha256=digest(asset_bindings), manifest_sha256=file_hash(directory/'manifest.json'))


def verify_source(spec):
    fixed = spec['execution']['official_source']
    current = source_identity(fixed['source']['id'], spec['execution']['runtime_root'], fresh=True)
    if current != fixed:
        raise ValueError('RoboCasa source differs from the frozen generation plan')
    for key in ('task_id', 'benchmark_id', 'robot_id', 'control_mode'):
        if current['source'][key] != spec['recipe'][key]:
            raise ValueError('RoboCasa source/recipe binding differs: '+key)
    if spec['recipe']['method'] != 'SOURCE_REPLAY' or spec['request']['max_candidates'] > len(current['episodes']):
        raise ValueError('RoboCasa replay requires a bounded finite source selection')
    return current


def prepare(source_id, runtime_root, archive_path):
    """Explicit fixed-archive setup; never download in a worker or catalog probe."""
    source, root = definition(source_id), Path(runtime_root).resolve()
    destination = root/'.local-data/source-replay'/source_id
    if destination.exists():
        return source_identity(source_id, root, fresh=True)
    archive = Path(archive_path)
    checked_file(archive, source, fresh=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.preparing-robocasa-', dir=destination.parent))
    try:
        data = staging/'data'
        data.mkdir()
        seen, total = set(), 0
        with tarfile.open(archive, 'r:') as packed:
            for entry in packed.getmembers():
                path = relative_path(entry.name)
                if entry.name in seen or not (entry.isdir() or entry.isfile()):
                    raise ValueError('Source archive has duplicate or nonregular members')
                seen.add(entry.name)
                total += entry.size
                if total > source['size_bytes'] or entry.size > source['size_bytes']:
                    raise ValueError('Source archive exceeds its fixed size budget')
                if entry.isdir() or path.parts[0] != 'lerobot' or len(path.parts)<3:
                    continue
                if path.parts[1] not in {'meta', 'extras', 'data'}:
                    continue
                target = data.joinpath(*path.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                with packed.extractfile(entry) as incoming, target.open('xb') as output:
                    shutil.copyfileobj(incoming, output, 1024**2)
        index = build_index(data, root, source)
        if digest(index) != source['source_index_sha256']:
            raise ValueError('Installed source/asset content differs from the reviewed index')
        atomic_json(staging/'manifest.json', dict(schema_version='robocasa-registry-source.v1', source=source, index=index))
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return source_identity(source_id, root, fresh=True)
