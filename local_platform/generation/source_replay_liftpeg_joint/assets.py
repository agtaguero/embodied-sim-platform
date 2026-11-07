"""Pinned joint controller, complete Panda scene and native import dependencies."""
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
# The smaller modules include conservative transitive imports from the native
# robot registry. Pinning them does not imply the joint controller executes IK.
DEPENDENCY_METADATA = {'numpy': 'numpy', 'torch': 'torch', 'gymnasium': 'gymnasium',
                       'sapien': 'sapien', 'h5py': 'h5py', 'matplotlib': 'matplotlib', 'absl-py': 'absl'}


def file_identity(path, root, fresh):
    path, root = Path(path).absolute(), Path(root).absolute()
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(parent.is_symlink() for parent in [path, *path.parents]) or not path.is_file()):
        raise ValueError('LiftPegUpright joint replay runtime file is missing, linked or outside its root')
    before = path.stat()
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    sha = file_hash(path) if fresh else _cached_hash(str(path), stamp)
    after = path.stat()
    if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('LiftPegUpright joint replay runtime file changed during verification')
    return {'path': str(path), 'sha256': sha, 'size_bytes': before.st_size}


def tree_identity(directory, *, fresh=False):
    if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
        raise ValueError('LiftPegUpright joint replay asset/module directory is missing or linked')
    files = {}
    for path in sorted(directory.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('LiftPegUpright joint replay asset/module tree contains a symbolic link')
        if path.is_file():
            identity = file_identity(path, directory, fresh)
            files[path.relative_to(directory).as_posix()] = {k: v for k, v in identity.items() if k != 'path'}
    if not files:
        raise ValueError('LiftPegUpright joint replay asset/module tree is empty')
    return files


def robot_asset_identity(package, *, fresh=False):
    root = package / 'assets/robots/panda'
    files = tree_identity(root, fresh=fresh)
    urdf = root / 'panda_v2.urdf'
    file_identity(urdf, root, fresh)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('LiftPegUpright joint replay Panda URDF exceeds parsing budget')
    try:
        model = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('LiftPegUpright joint replay Panda URDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model.iter('joint')
              if node.get('type') != 'fixed']
    expected_joints = ([(f'panda_joint{i}', 'revolute') for i in range(1, 8)]
                       + [('panda_finger_joint1', 'prismatic'), ('panda_finger_joint2', 'prismatic')])
    if joints != expected_joints:
        raise ValueError('LiftPegUpright joint replay requires seven Panda arm joints and two finger joints')
    tcp = model.find("./joint[@name='panda_hand_tcp_joint']")
    if (tcp is None or tcp.get('type') != 'fixed'
            or tcp.find('parent') is None or tcp.find('parent').get('link') != 'panda_hand'
            or tcp.find('child') is None or tcp.find('child').get('link') != 'panda_hand_tcp'
            or tcp.find('origin') is None
            or tcp.find('origin').get('xyz', '').split() != ['0', '0', '0.1034']
            or tcp.find('origin').get('rpy', '').split() != ['0', '0', '0']):
        raise ValueError('LiftPegUpright joint replay requires the official Panda TCP offset')
    resources = []
    for node in model.iter():
        relative = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if relative:
            if any(c in relative for c in (':', '\\', '%', '?', '#')) or Path(relative).is_absolute():
                raise ValueError('LiftPegUpright joint replay Panda resource URI is invalid')
            path = root / relative
            file_identity(path, root, fresh)
            resources.append(path)
    validate_asset_references(resources, root)
    return {'robot_uid': 'panda', 'urdf_path': str(urdf), 'trees': {str(root): files}}


def dependency_identity(site, runtime_root, *, fresh=False):
    """Freeze native simulation/data imports and conservative transitive registry imports."""
    # generation-maniskill intentionally overlays NumPy 1.x before its read-only
    # ManiSkill base site. Freeze the actual worker import, not the base NumPy.
    overlay = Path(runtime_root) / '.runtimes/envs/generation-maniskill/lib' / site.parent.name / 'site-packages'
    sites = {name: overlay if name == 'numpy' else site
             for name in (*DEPENDENCIES, *DEPENDENCY_METADATA)}
    distributions = {}
    for directory in set(sites.values()):
        for dist in importlib.metadata.distributions(path=[str(directory)]):
            name = dist.metadata.get('Name', '').lower().replace('_', '-')
            if name in sites and sites[name] == directory:
                if name in distributions:
                    raise ValueError('LiftPegUpright joint replay has duplicate runtime dependency metadata')
                distributions[name] = dist
    result = {}
    for name, directory in sites.items():
        if name not in distributions:
            raise ValueError('LiftPegUpright joint replay runtime dependency is missing: ' + name)
        dist = distributions[name]
        if name == 'numpy' and dist.version != '1.26.4':
            raise ValueError('LiftPegUpright joint replay requires the generation NumPy 1.26.4 overlay')
        metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
        if len(metadata) != 1:
            raise ValueError('LiftPegUpright joint replay runtime metadata path is ambiguous: ' + name)
        item = {'version': dist.version,
                'metadata': file_identity(Path(dist.locate_file(metadata[0])).absolute(), directory, fresh)}
        module = directory / {**DEPENDENCIES, **DEPENDENCY_METADATA}[name]
        item.update(module_root=str(module), entrypoint=file_identity(module / '__init__.py', directory, fresh))
        if name in DEPENDENCIES:
            item['files'] = tree_identity(module, fresh=fresh)
        result[name] = item
    return result


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    root = Path(runtime_root).resolve()
    package = Path(package_asset_root).absolute().parent
    expected = registry()['native_sources']
    native_sources = {name: file_identity(package / name, package, fresh) for name in expected}
    if any(native_sources[name]['sha256'] != value for name, value in expected.items()):
        raise ValueError('LiftPegUpright joint replay native task/controller/state loader differs from official 3.0.1')
    official_assets = {name: file_identity(package / name, package, fresh)
                       for name in registry()['official_assets']}
    if any(official_assets[name]['sha256'] != digest for name, digest in registry()['official_assets'].items()):
        raise ValueError('LiftPegUpright joint replay official Panda/scene asset differs')
    robot = robot_asset_identity(package, fresh=fresh)
    trees = {name: {'root': str(package / relative), 'files': tree_identity(package / relative, fresh=fresh)}
             for name, relative in TREES.items()}
    for name, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        directory = Path(trees[name]['root'])
        validate_asset_references([directory / filename], directory)
    gpu = file_identity(root / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', root, fresh)
    dependencies = dependency_identity(package.parent, root, fresh=fresh)
    return {'schema_version': 'maniskill-liftpeg-joint-replay-assets.v1', 'runtime_root': str(root),
            'package_root': str(package), 'native_sources': native_sources, 'official_assets': official_assets, 'robot': robot,
            'trees': trees, 'physx_gpu_library': gpu, 'runtime_dependencies': dependencies}


def verify_assets(expected):
    current = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if current != expected:
        raise ValueError('LiftPegUpright joint replay runtime source/scene/runtime dependencies changed after plan freeze')
    return current
