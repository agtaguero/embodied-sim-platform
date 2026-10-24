"""Freeze the complete installed YCB, wrist-camera Panda, table and ground assets."""
from pathlib import Path
import functools
import json
import xml.etree.ElementTree as ET

from ..dataset import digest
from ..source_replay import _cached_hash, file_hash
from ..source_replay_assets import validate_asset_references


def _validate_graph(root, entries):
    resources = []
    for entry in entries:
        path = root / entry
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('Required YCB asset entry point is missing or escapes')
        if path.suffix == '.urdf':
            if path.stat().st_size > 4 * 1024**2:
                raise ValueError('YCB robot URDF exceeds parsing budget')
            try:
                model = ET.parse(path)
            except ET.ParseError as exc:
                raise ValueError('Invalid YCB native robot XML') from exc
            for node in model.iter():
                ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
                if ref:
                    if any(v in ref for v in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                        raise ValueError('Invalid YCB robot resource URI')
                    resources.append(path.parent / ref)
        else:
            resources.append(path)
    validate_asset_references(resources, root)


@functools.lru_cache(maxsize=16)
def _cached_graph(root, content_sha256, entries):
    _validate_graph(Path(root), entries)


def tree_identity(directory, entries=(), *, fresh=False):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Missing or linked YCB generation asset tree')
    root = root.resolve()
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('YCB generation assets must be regular files')
        if not path.is_file():
            continue
        before = path.stat()
        stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        sha = file_hash(path) if fresh else _cached_hash(str(path), stamp)
        after = path.stat()
        if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('YCB generation asset changed during verification')
        files[path.relative_to(root).as_posix()] = {'size_bytes': before.st_size, 'sha256': sha}
    if not files:
        raise ValueError('Empty YCB generation asset tree')
    if fresh:
        _validate_graph(root, entries)
    else:
        _cached_graph(str(root), digest(files), tuple(entries))
    return {'root': str(root), 'files': files, 'sha256': digest(files)}


def asset_identity(asset_root, package_asset_root, *, fresh=False):
    package = Path(package_asset_root).resolve().parent
    roots = {'ycb': Path(asset_root).resolve() / 'data/assets/mani_skill2_ycb',
             'robot': package / 'assets/robots/panda',
             'table': package / 'utils/scene_builder/table/assets',
             'ground': package / 'utils/building/assets'}
    model_info = json.loads((roots['ycb'] / 'info_pick_v0.json').read_text())
    if not isinstance(model_info, dict) or not model_info:
        raise ValueError('YCB model registry must be a nonempty object')
    if any(not isinstance(name, str) or Path(name).name != name or name in {'.', '..'} for name in model_info):
        raise ValueError('Invalid YCB model name')
    entries = {'ycb': [f'models/{name}/{file}' for name in sorted(model_info) for file in ('textured.obj', 'collision.ply')],
               'robot': ['panda_v3.urdf'], 'table': ['table.glb'], 'ground': ['grid_texture.png']}
    trees = {name: tree_identity(path, entries[name], fresh=fresh) for name, path in roots.items()}
    required = {'ycb': ('info_pick_v0.json',), 'robot': ('panda_v3.urdf', 'panda_v3.srdf'), 'table': ('table.glb',),
                'ground': ('grid_texture.png',)}
    for name, paths in required.items():
        if any(p not in trees[name]['files'] for p in paths):
            raise ValueError('Required YCB native asset missing: ' + name)
    return {'package_root': str(package), 'asset_root': str(Path(asset_root).resolve()),
            'package_asset_root': str(Path(package_asset_root).resolve()),
            'urdf': str(roots['robot'] / 'panda_v3.urdf'), 'trees': trees}


def verify_assets(expected):
    current = asset_identity(expected['asset_root'], expected['package_asset_root'], fresh=True)
    if current != expected:
        raise ValueError('YCB native assets differ from the frozen execution identity')
    return current
