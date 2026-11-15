"""Shared installed-file verification and PPO publication/scene binding."""
from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import xml.etree.ElementTree as ET
from pathlib import Path

from ..source_replay_assets import validate_asset_references

REVISION = 'd674485bbffdd533914e52d272fdda34c0515608'
SOURCE_SHA256 = 'ffe4f019513de92d2d2e6638126422865bf24e06390f77df68e71a1d2e237f77'
SOURCE_RELATIVE = 'examples/baselines/ppo/ppo_fast.py'
ASSET_TREES = {'panda': 'assets/robots/panda', 'table': 'utils/scene_builder/table/assets',
               'ground': 'utils/building/assets'}


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _hash(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            result.update(chunk)
    return result.hexdigest()


@functools.lru_cache(maxsize=1024)
def _cached_hash(path, stamp):
    return _hash(Path(path))


def _regular(path, root):
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(p.is_symlink() for p in [path, *path.parents]) or not path.is_file()):
        raise ValueError('PPO asset/source is missing, linked or outside its root: ' + str(path))
    return path


def _file(path, root, fresh):
    _regular(path, root)
    before = _stamp(path)
    digest = _hash(path) if fresh else _cached_hash(str(path), before)
    if _stamp(path) != before:
        raise ValueError('PPO asset/source changed during verification')
    return {'path': str(path), 'size_bytes': before[2], 'sha256': digest}


DEPENDENCIES = {'pytorch-kinematics': 'pytorch_kinematics', 'lxml': 'lxml',
                'pytorch-seed': 'pytorch_seed', 'arm-pytorch-utilities': 'arm_pytorch_utilities',
                'pyyaml': 'yaml'}
DEPENDENCY_METADATA = ('numpy', 'torch', 'matplotlib', 'absl-py')


def dependency_identity(site, *, fresh=False):
    distributions = {}
    for dist in importlib.metadata.distributions(path=[str(site)]):
        name = dist.metadata.get('Name', '').lower().replace('_', '-')
        if name in {*DEPENDENCIES, *DEPENDENCY_METADATA}:
            if name in distributions:
                raise ValueError('EE PPO has duplicate installed IK dependency metadata')
            distributions[name] = dist
    result = {}
    for name in (*DEPENDENCIES, *DEPENDENCY_METADATA):
        if name not in distributions:
            raise ValueError('EE PPO IK dependency is missing: ' + name)
        dist = distributions[name]
        metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
        if len(metadata) != 1:
            raise ValueError('EE PPO IK dependency metadata path is ambiguous: ' + name)
        item = {'version': dist.version, 'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}
        if name in DEPENDENCIES:
            module = site / DEPENDENCIES[name]
            if module.is_symlink() or not module.is_dir() or module.resolve() != module:
                raise ValueError('EE PPO IK module is missing or linked: ' + name)
            files = {}
            for path in sorted(module.rglob('*')):
                if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
                    continue
                if path.is_symlink():
                    raise ValueError('EE PPO IK dependency contains a symbolic link')
                if path.is_file():
                    value = _file(path, module, fresh)
                    files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
            if not files:
                raise ValueError('EE PPO IK dependency code is empty')
            item.update(module_root=str(module), files=files)
        result[name] = item
    return result


def initialization_dependency_identity(site, *, label, fresh=False, file_identity=_file):
    """Bind the installed transforms3d used by native euler2quat initialization."""
    distributions = [dist for dist in importlib.metadata.distributions(path=[str(site)])
                     if dist.metadata.get('Name', '').lower().replace('_', '-') == 'transforms3d']
    if len(distributions) != 1:
        raise ValueError(f'{label} PPO transforms3d metadata is missing or ambiguous')
    dist = distributions[0]
    metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
    if len(metadata) != 1:
        raise ValueError(f'{label} PPO transforms3d metadata path is ambiguous')
    module = site / 'transforms3d'
    if module.is_symlink() or not module.is_dir() or module.resolve() != module:
        raise ValueError(f'{label} PPO transforms3d module is missing or linked')
    files = {}
    for path in sorted(module.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError(f'{label} PPO transforms3d contains a symbolic link')
        if path.is_file():
            value = file_identity(path, module, fresh)
            files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
    if not {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'} <= files.keys():
        raise ValueError(f'{label} PPO transforms3d source is incomplete')
    return {'transforms3d': {'version': dist.version, 'module_root': str(module), 'files': files,
        'metadata': file_identity(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}}


def panda_scene_assets(runtime, package, *, asset_trees, urdf_name, fresh, file_identity, regular):
    trees = {}
    for name, relative in asset_trees.items():
        root = package / relative
        if root.is_symlink() or not root.is_dir() or root.resolve() != root:
            raise ValueError('PPO scene asset directory is missing or linked')
        files = {}
        for path in sorted(root.rglob('*')):
            if path.is_symlink():
                raise ValueError('PPO scene asset tree contains a symbolic link')
            if path.is_file():
                value = file_identity(path, root, fresh)
                files[path.relative_to(root).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
        if not files:
            raise ValueError('PPO scene asset tree is empty')
        trees[name] = {'root': str(root), 'files': files}
    robot = package / asset_trees['panda']
    urdf = regular(robot / urdf_name, robot)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('PPO Panda URDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('PPO Panda URDF is invalid') from exc
    resources = []
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('PPO Panda resource URI is invalid')
            resources.append(regular(robot / ref, robot))
    validate_asset_references(resources, robot)
    for key, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        root = Path(trees[key]['root'])
        validate_asset_references([regular(root / filename, root)], root)
    gpu = file_identity(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    return trees, urdf, gpu


def publication_identity(runtime, task_id, fixed, *, label, source_sha256, fresh, file_identity):
    source = file_identity(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / task_id
    model = file_identity(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = file_identity(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != source_sha256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError(f'{label} PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError(f'{label} PPO official metadata differs from its fixed revision')
    return source, model, metadata


def native_source_identity(package, pins, *, label, fresh, file_identity):
    native_sources = {name: file_identity(package / name, package, fresh) for name in pins}
    if any(native_sources[name]['sha256'] != expected for name, expected in pins.items()):
        raise ValueError(f'{label} PPO native source differs from official ManiSkill 3.0.1')
    return native_sources
