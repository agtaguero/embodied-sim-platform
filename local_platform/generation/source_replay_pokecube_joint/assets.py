"""Current official task/controller/state-loader and complete Panda scene assets."""
from __future__ import annotations

from pathlib import Path

from ..source_replay import _cached_hash, file_hash
from ..source_replay_assets import validate_asset_references
from ..source_replay_maniskill_layouts import robot_asset_identity
from .source import definition, registry

TREES = {'table': 'utils/scene_builder/table/assets', 'ground': 'utils/building/assets'}


def file_identity(path, root, fresh):
    path, root = Path(path).absolute(), Path(root).absolute()
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(parent.is_symlink() for parent in [path, *path.parents]) or not path.is_file()):
        raise ValueError('PokeCube replay runtime file is missing, linked or outside its root')
    before = path.stat()
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    sha = file_hash(path) if fresh else _cached_hash(str(path), stamp)
    after = path.stat()
    if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('PokeCube replay runtime file changed during verification')
    return {'path': str(path), 'sha256': sha, 'size_bytes': before.st_size}


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    root = Path(runtime_root).resolve()
    package = Path(package_asset_root).absolute().parent
    native_sources = {name: file_identity(package / name, package, fresh)
                      for name in registry()['native_sources']}
    if any(native_sources[name]['sha256'] != expected for name, expected in registry()['native_sources'].items()):
        raise ValueError('PokeCube replay native task/controller/state loader differs from official 3.0.1')
    robot = robot_asset_identity(definition(), root / '.runtimes/assets/maniskill',
                                 package / 'assets', fresh=fresh)
    trees = {}
    for name, relative in TREES.items():
        directory = package / relative
        if directory.is_symlink() or directory.resolve() != directory or not directory.is_dir():
            raise ValueError('PokeCube replay scene asset directory is missing or linked')
        files = {}
        for path in sorted(directory.rglob('*')):
            if path.is_symlink():
                raise ValueError('PokeCube replay scene asset tree contains a symbolic link')
            if path.is_file():
                identity = file_identity(path, directory, fresh)
                files[path.relative_to(directory).as_posix()] = {k: v for k, v in identity.items() if k != 'path'}
        if not files:
            raise ValueError('PokeCube replay scene asset tree is empty')
        trees[name] = {'root': str(directory), 'files': files}
    for name, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        directory = Path(trees[name]['root'])
        validate_asset_references([directory / filename], directory)
    gpu = file_identity(root / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', root, fresh)
    return {'schema_version': 'maniskill-pokecube-joint-replay-assets.v1', 'runtime_root': str(root),
            'package_root': str(package), 'native_sources': native_sources, 'robot': robot,
            'trees': trees, 'physx_gpu_library': gpu}


def verify_assets(expected):
    current = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if current != expected:
        raise ValueError('PokeCube replay runtime source/scene assets changed after plan freeze')
    return current
