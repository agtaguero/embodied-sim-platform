"""Byte identities for the package assets used by official Panda experts."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import xml.etree.ElementTree as ET

from .source_replay_assets import validate_asset_references

TREES = ('assets/robots/panda', 'utils/scene_builder/table/assets', 'utils/building/assets')
URDFS = {'panda': 'panda_v2.urdf', 'panda_wristcam': 'panda_v3.urdf', 'panda_stick': 'panda_stick.urdf'}


def _stamp(value):
    return value.st_dev, value.st_ino, value.st_mode, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def asset_identity(package_asset_root, robot):
    if robot not in URDFS:
        raise ValueError('Unsupported official Panda expert robot')
    package = Path(package_asset_root).absolute().parent
    if package.resolve() != package:
        raise ValueError('Panda expert package cannot use symbolic links')
    files, snapshots, inventories = {}, {}, {}
    for name in TREES:
        directory = package / name
        if directory.resolve() != directory or not directory.is_dir():
            raise ValueError('Missing or linked Panda expert asset tree: ' + name)
        paths = sorted(directory.rglob('*'))
        inventories[directory] = paths
        if not paths:
            raise ValueError('Empty Panda expert asset tree: ' + name)
        for path in paths:
            before = path.lstat()
            if stat.S_ISDIR(before.st_mode):
                continue
            if not stat.S_ISREG(before.st_mode):
                raise ValueError('Panda expert assets must be regular files: ' + str(path))
            checksum = hashlib.sha256()
            with path.open('rb') as stream:
                if _stamp(os.fstat(stream.fileno())) != _stamp(before):
                    raise ValueError('Panda expert asset changed before reading')
                for block in iter(lambda: stream.read(1024**2), b''):
                    checksum.update(block)
                if _stamp(os.fstat(stream.fileno())) != _stamp(before):
                    raise ValueError('Panda expert asset changed during reading')
            snapshots[path] = _stamp(before)
            files[path.relative_to(package).as_posix()] = {'size_bytes': before.st_size, 'sha256': checksum.hexdigest()}
    robot_root = package / TREES[0]
    urdf = robot_root / URDFS[robot]
    if urdf.stat().st_size > 4*1024**2:
        raise ValueError('Panda expert URDF exceeds parsing budget')
    try:
        model = ET.fromstring(urdf.read_bytes())
    except ET.ParseError as exc:
        raise ValueError('Invalid Panda expert URDF') from exc
    references = [urdf.parent / node.get('filename') for node in model.iter()
                  if node.tag in {'mesh', 'texture'} and node.get('filename')]
    validate_asset_references(references, robot_root)
    validate_asset_references([package / TREES[1] / 'table.glb'], package / TREES[1])
    validate_asset_references([package / TREES[2] / 'grid_texture.png'], package / TREES[2])
    if any(sorted(directory.rglob('*')) != paths for directory, paths in inventories.items()):
        raise ValueError('Panda expert asset inventory changed during verification')
    if any(_stamp(path.lstat()) != before for path, before in snapshots.items()):
        raise ValueError('Panda expert asset changed during verification')
    return {'schema_version': 'maniskill-panda-expert-assets.v1', 'package_root': str(package),
            'robot_id': robot, 'urdf_path': str(urdf), 'files': files}


def verify_assets(expected, package_asset_root, robot):
    actual = asset_identity(package_asset_root, robot)
    if actual != expected:
        raise ValueError('Panda expert assets differ from frozen execution')
    return actual
