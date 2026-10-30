"""Pinned EE-position controller/IK, PushT task math, complete PandaStick scene and dependencies."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..source_replay import _cached_hash, file_hash
from ..source_replay_assets import validate_asset_references
from .source import registry

TREES = {'table': 'utils/scene_builder/table/assets', 'ground': 'utils/building/assets'}
DEPENDENCIES = {'pytorch-kinematics': 'pytorch_kinematics', 'lxml': 'lxml',
                'pytorch-seed': 'pytorch_seed', 'arm-pytorch-utilities': 'arm_pytorch_utilities',
                'pyyaml': 'yaml', 'transforms3d': 'transforms3d'}
DEPENDENCY_METADATA = ('numpy', 'torch', 'matplotlib', 'absl-py')


def file_identity(path, root, fresh):
    path, root = Path(path).absolute(), Path(root).absolute()
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(parent.is_symlink() for parent in [path, *path.parents]) or not path.is_file()):
        raise ValueError('PushT position replay runtime file is missing, linked or outside its root')
    before = path.stat()
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    sha = file_hash(path) if fresh else _cached_hash(str(path), stamp)
    after = path.stat()
    if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('PushT position replay runtime file changed during verification')
    return {'path': str(path), 'sha256': sha, 'size_bytes': before.st_size}


def tree_identity(directory, *, fresh=False):
    if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
        raise ValueError('PushT position replay asset/module directory is missing or linked')
    files = {}
    for path in sorted(directory.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('PushT position replay asset/module tree contains a symbolic link')
        if path.is_file():
            identity = file_identity(path, directory, fresh)
            files[path.relative_to(directory).as_posix()] = {k: v for k, v in identity.items() if k != 'path'}
    if not files:
        raise ValueError('PushT position replay asset/module tree is empty')
    return files


def robot_asset_identity(package, *, fresh=False):
    root = package / 'assets/robots/panda'
    files = tree_identity(root, fresh=fresh)
    urdf = root / 'panda_stick.urdf'
    file_identity(urdf, root, fresh)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('PushT position replay PandaStick URDF exceeds parsing budget')
    try:
        model = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('PushT position replay PandaStick URDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model.iter('joint')
              if node.get('type') != 'fixed']
    if joints != [(f'panda_joint{i}', 'revolute') for i in range(1, 8)]:
        raise ValueError('PushT position replay requires seven PandaStick arm joints without fingers')
    tcp = model.find("./joint[@name='panda_hand_tcp_joint']")
    if (tcp is None or tcp.get('type') != 'fixed'
            or tcp.find('parent') is None or tcp.find('parent').get('link') != 'panda_hand'
            or tcp.find('child') is None or tcp.find('child').get('link') != 'panda_hand_tcp'
            or tcp.find('origin') is None
            or tcp.find('origin').get('xyz', '').split() != ['0', '0', '0.15']
            or tcp.find('origin').get('rpy', '').split() != ['0', '0', '0']):
        raise ValueError('PushT position replay requires the official PandaStick TCP offset')
    resources = []
    for node in model.iter():
        relative = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if relative:
            if any(c in relative for c in (':', '\\', '%', '?', '#')) or Path(relative).is_absolute():
                raise ValueError('PushT position replay PandaStick resource URI is invalid')
            path = root / relative
            file_identity(path, root, fresh)
            resources.append(path)
    validate_asset_references(resources, root)
    return {'robot_uid': 'panda_stick', 'urdf_path': str(urdf), 'trees': {str(root): files}}


def dependency_identity(site, *, fresh=False):
    """Freeze installed task-math and GPU IK modules/binaries with distribution metadata."""
    distributions = {}
    for dist in importlib.metadata.distributions(path=[str(site)]):
        name = dist.metadata.get('Name', '').lower().replace('_', '-')
        if name in {*DEPENDENCIES, *DEPENDENCY_METADATA}:
            if name in distributions:
                raise ValueError('PushT position replay has duplicate IK dependency metadata')
            distributions[name] = dist
    result = {}
    for name in (*DEPENDENCIES, *DEPENDENCY_METADATA):
        if name not in distributions:
            raise ValueError('PushT position replay IK dependency is missing: ' + name)
        dist = distributions[name]
        metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
        if len(metadata) != 1:
            raise ValueError('PushT position replay IK metadata path is ambiguous: ' + name)
        item = {'version': dist.version, 'metadata': file_identity(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}
        if name in DEPENDENCIES:
            module = site / DEPENDENCIES[name]
            item.update(module_root=str(module), files=tree_identity(module, fresh=fresh))
        result[name] = item
    return result


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    root = Path(runtime_root).resolve()
    package = Path(package_asset_root).absolute().parent
    expected = registry()['native_sources']
    native_sources = {name: file_identity(package / name, package, fresh) for name in expected}
    if any(native_sources[name]['sha256'] != value for name, value in expected.items()):
        raise ValueError('PushT position replay native task/controller/IK/state loader differs from official 3.0.1')
    official_assets = {name: file_identity(package / name, package, fresh)
                       for name in registry()['official_assets']}
    if any(official_assets[name]['sha256'] != digest for name, digest in registry()['official_assets'].items()):
        raise ValueError('PushT position replay official PandaStick/scene asset differs')
    robot = robot_asset_identity(package, fresh=fresh)
    trees = {name: {'root': str(package / relative), 'files': tree_identity(package / relative, fresh=fresh)}
             for name, relative in TREES.items()}
    for name, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        directory = Path(trees[name]['root'])
        validate_asset_references([directory / filename], directory)
    gpu = file_identity(root / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', root, fresh)
    dependencies = dependency_identity(package.parent, fresh=fresh)
    return {'schema_version': 'maniskill-pusht-pos-replay-assets.v1', 'runtime_root': str(root),
            'package_root': str(package), 'native_sources': native_sources, 'official_assets': official_assets, 'robot': robot,
            'trees': trees, 'physx_gpu_library': gpu, 'ik_dependencies': dependencies}


def verify_assets(expected):
    current = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if current != expected:
        raise ValueError('PushT position replay runtime source/scene/IK dependencies changed after plan freeze')
    return current
