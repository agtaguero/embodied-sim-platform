"""Fixed, data-only RoboCasa source archives and reviewed asset closures."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
import xml.etree.ElementTree as ET

from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest
from .source_replay import checked_file, file_hash
from local_platform.runtime_paths import runtime_source

ROOT = Path(__file__).resolve().parents[2]
SEMANTIC_ASSETS = ROOT / 'config/generation/robocasa-bootstrap-assets.json'
# These are immutable logical names in reviewed official source manifests.
# Physical locations belong to the current runtime layout, below sources/.
ASSET_PREFIX = '.runtimes/robocasa-source/robocasa/models/assets/'
ASSET_PREFIXES = (ASSET_PREFIX, '.runtimes/robocasa-robosuite-source/robosuite/models/assets/')


def definitions():
    value = read_json(ROOT / 'config/generation/robocasa-sources.json')
    if value.get('schema_version') != 'robocasa-official-sources.v1':
        raise ValueError('Invalid RoboCasa source registry')
    return value['sources']


def definition(source_id):
    for source in definitions():
        if source['id'] == source_id:
            return source
    raise ValueError('Unregistered RoboCasa source')


def relative_path(value):
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or '..' in path.parts or '\\' in value:
        raise ValueError('Unsafe source-relative path')
    return path


def manifest_asset_path(name, runtime_root):
    """Locate a fixed asset name; never translate a frozen execution identity."""
    relative = relative_path(name)
    if str(relative) != name or not name.startswith(ASSET_PREFIXES):
        raise ValueError('Invalid reviewed asset name')
    return runtime_source(runtime_root, relative.parts[1]).joinpath(*relative.parts[2:])


def asset_logical_path(path, runtime_root):
    """Keep source-index content names stable while binding new resolved paths."""
    relative = Path(path).relative_to(Path(runtime_root) / '.runtimes/sources')
    name = '.runtimes/' + relative.as_posix()
    # The reviewed official model names include cabinets/../../textures. Keep
    # that spelling in the fixed index, but validate its normalized destination
    # against the same registered asset roots before returning it.
    if not name.startswith(ASSET_PREFIXES):
        raise ValueError('Invalid reviewed asset name')
    manifest_asset_path(os.path.normpath(name), runtime_root)
    return name


def asset_path(value, runtime_root):
    """Match the pinned official path relocation, never accept arbitrary paths."""
    root, parts = Path(runtime_root), PurePosixPath(value).parts
    if '://' in value or '\\' in value:
        raise ValueError('Unsafe RoboCasa model resource')
    package = 'robosuite' if 'robosuite' in parts else 'robocasa' if 'robocasa' in parts else None
    if package is None:
        raise ValueError('Unrecognized native model resource prefix')
    suffix = parts[max(i for i, part in enumerate(parts) if part == package)+1:]
    if suffix[:2] != ('models', 'assets'):
        raise ValueError('Native resource is outside the asset tree')
    if len(suffix) < 3:
        raise ValueError('Native resource is not a file')
    if suffix[2] in {'fixtures', 'textures', 'objects', 'generative_textures'}:
        package = 'robocasa'
    tree = 'robocasa-source' if package == 'robocasa' else 'robocasa-robosuite-source'
    package_root = runtime_source(root, tree) / package
    path = package_root / Path(*suffix)
    # The official cabinet XML contains assets/fixtures/cabinets/../../textures.
    # Preserve that reviewed logical name while forbidding escape from assets.
    if not Path(os.path.normpath(path)).is_relative_to(package_root/'models/assets'):
        raise ValueError('Native resource escapes the asset tree')
    return path


def read_model(path):
    with gzip.open(path, 'rb') as stream:
        data = stream.read(20 * 1024**2 + 1)
    if len(data) > 20 * 1024**2 or b'<!DOCTYPE' in data or b'<!ENTITY' in data:
        raise ValueError('Invalid source model XML')
    tree = ET.fromstring(data)
    if tree.findall('.//include') or tree.findall('.//plugin'):
        raise ValueError('Source model cannot load extra XML or executable plugins')
    return data.decode(), tree


def semantic_assets(runtime_root, *, fresh=False):
    """Validate the fixed bootstrap files without constructing a native scene.

    KitchenArena builds Python fixture regions before loading the recorded scene.
    Those XML/YAML inputs affect native success even when the final model's mesh
    and texture references are unchanged. The reviewed list covers all 108 fixed
    source episodes; its own bytes are part of the provider and source identity.
    """
    raw = SEMANTIC_ASSETS.read_bytes()
    if len(raw) > 512 * 1024:
        raise ValueError('Bootstrap resource manifest exceeds its bounded size')
    value = json.loads(raw)
    if (value.get('schema_version') != 'robocasa-bootstrap-assets.v1'
            or value.get('task_id') != 'PickPlaceCounterToSink'
            or value.get('source_episode_count') != 108
            or not isinstance(value.get('resources'), list)):
        raise ValueError('Invalid fixed RoboCasa bootstrap resource manifest')
    resources, seen = [], set()
    for item in value['resources']:
        if not isinstance(item, dict) or set(item) != {'path', 'size_bytes', 'sha256'}:
            raise ValueError('Invalid bootstrap resource record')
        name = item['path']
        if not isinstance(name, str):
            raise ValueError('Invalid bootstrap resource path')
        relative = relative_path(name)
        if (str(relative) != name or not name.startswith(ASSET_PREFIX)
                or relative.suffix not in {'.xml', '.yaml'} or name in seen
                or type(item['size_bytes']) is not int or not 0 < item['size_bytes'] <= 1024**2
                or not isinstance(item['sha256'], str) or len(item['sha256']) != 64
                or any(c not in '0123456789abcdef' for c in item['sha256'])):
            raise ValueError('Invalid or duplicate bootstrap resource')
        path = manifest_asset_path(name, runtime_root)
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=fresh)
        if fresh:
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
            else:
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


def build_index(directory, runtime_root):
    """CPU structural validation with original float64 commands and finite states."""
    import numpy as np
    import pyarrow.parquet as pq
    directory, root = Path(directory), Path(runtime_root)
    resources, semantic_sha256 = semantic_assets(root, fresh=True)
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
            path = asset_path(value, root)
            relative = asset_logical_path(path, root)
            if relative not in assets:
                if not path.is_file():
                    raise ValueError('Missing reviewed native source asset: '+str(path))
                assets[relative] = dict(path=relative, size_bytes=path.stat().st_size, sha256=file_hash(path))
        episodes.append(dict(key=ep.name, steps=len(actions), state_width=states.shape[1]))
    return dict(schema_version='robocasa-source-index.v2', files=files,
                semantic_assets_sha256=semantic_sha256,
                assets=sorted(assets.values(), key=lambda item:item['path']), episodes=episodes)


def source_identity(source_id, runtime_root, *, fresh=False):
    source, root = definition(source_id), Path(runtime_root)
    directory = root/'.local-data/source-replay'/source_id
    if directory.is_symlink() or not (directory/'manifest.json').is_file():
        raise ValueError('RoboCasa 官方示范尚未准备：'+source_id)
    manifest = read_json(directory/'manifest.json')
    index = manifest.get('index', {})
    resources, semantic_sha256 = semantic_assets(root, fresh=fresh)
    if (manifest.get('source') != source or digest(index) != source['source_index_sha256']
            or semantic_sha256 != source['semantic_assets_sha256']
            or index.get('semantic_assets_sha256') != semantic_sha256
            or index.get('schema_version') != 'robocasa-source-index.v2'
            or len(index.get('episodes', [])) != source['episode_count']):
        raise ValueError('RoboCasa source index differs from the reviewed fixed registry')
    for item in index['files']:
        checked_file(directory/'data'/Path(*relative_path(item['path']).parts), item, fresh=fresh)
    asset_bindings = []
    for item in index['assets']:
        path = asset_path(str(root/item['path']), root)
        if asset_logical_path(path, root) != item['path']:
            raise ValueError('Reviewed asset path has an unexpected package mapping')
        # Existing runtime asset links are intentional. Verify the final target
        # bytes and include the resolved target in every frozen execution plan.
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=fresh)
        asset_bindings.append(dict(path=item['path'], resolved_path=str(resolved), sha256=item['sha256']))
    if fresh and build_index(directory/'data', root) != index:
        raise ValueError('RoboCasa source bytes, episode layout or assets changed')
    return dict(source=source, directory=str(directory), episodes=index['episodes'],
                source_index_sha256=source['source_index_sha256'],
                semantic_assets_sha256=semantic_sha256,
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
        index = build_index(data, root)
        if digest(index) != source['source_index_sha256']:
            raise ValueError('Installed source/asset content differs from the reviewed index')
        atomic_json(staging/'manifest.json', dict(schema_version='robocasa-source.v1', source=source, index=index))
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return source_identity(source_id, root, fresh=True)
