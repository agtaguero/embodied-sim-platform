"""Freeze the installed SO100 robot, table and ground asset closure."""
from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from ..source_replay_assets import validate_asset_references

JOINTS = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']
ROOTS = ('assets/robots/so100', 'utils/scene_builder/table/assets', 'utils/building/assets')
SOURCES = ('examples/motionplanning/so100/solutions/pick_cube.py',
           'examples/motionplanning/so100/motionplanner.py',
           'examples/motionplanning/two_finger_gripper/motionplanner.py',
           'agents/robots/so100/so_100.py', 'envs/tasks/tabletop/pick_cube.py',
           'envs/tasks/tabletop/pick_cube_cfgs.py', 'utils/scene_builder/table/scene_builder.py',
           'utils/building/ground.py')


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            digest.update(chunk)
    return digest.hexdigest()


@functools.lru_cache(maxsize=512)
def _cached_hash(path, stamp):
    return _hash(path)


def _stamp(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _regular(path, root):
    if not path.is_relative_to(root) or path.resolve() != path or any(p.is_symlink() for p in [path, *path.parents] if p != root.parent):
        raise ValueError('SO100 asset/source paths cannot escape or use symbolic links')
    if not path.is_file():
        raise ValueError('Missing SO100 asset/source file: ' + str(path))
    return path


def asset_identity(package_asset_root, *, fresh=False):
    root = Path(package_asset_root).absolute().parent
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Missing SO100 installed package root')
    urdf = _regular(root / ROOTS[0] / 'so100.urdf', root)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('SO100 URDF exceeds parsing budget')
    _regular(urdf.with_suffix('.srdf'), root)
    try:
        tree = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('Invalid SO100 URDF') from exc
    active = [j for j in tree.findall('joint') if j.get('type') != 'fixed']
    if {j.get('name') for j in active} != set(JOINTS) or len(active) != 6 or any(j.get('type') != 'revolute' for j in active):
        raise ValueError('SO100 requires the six reviewed revolute joints')
    try:
        limits = {j.get('name'): [float(j.find('limit').get('lower')), float(j.find('limit').get('upper'))] for j in active}
    except (TypeError, AttributeError, ValueError) as exc:
        raise ValueError('Invalid SO100 joint limits') from exc
    import math
    if any(not all(math.isfinite(v) for v in pair) or pair[0] >= pair[1] for pair in limits.values()):
        raise ValueError('Invalid SO100 joint limits')
    references = []
    for node in tree.iter():
        value = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if value:
            if urlsplit(value).scheme or Path(value).is_absolute() or '\\' in value:
                raise ValueError('SO100 URDF contains unsupported resource reference')
            references.append(_regular((urdf.parent / value).absolute(), root))
    validate_asset_references(references, urdf.parent)
    validate_asset_references([root / 'utils/scene_builder/table/assets/table.glb'], root / ROOTS[1])
    validate_asset_references([root / 'utils/building/assets/grid_texture.png'], root / ROOTS[2])
    paths = set()
    for name in ROOTS:
        directory = root / name
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('Missing or linked SO100 asset directory')
        for path in directory.rglob('*'):
            if path.is_symlink():
                raise ValueError('Linked SO100 asset file')
            if path.is_file():
                paths.add(path)
    paths.update(root / name for name in SOURCES)
    files = {}
    for path in sorted(paths):
        _regular(path, root)
        before = _stamp(path)
        sha = _hash(path) if fresh else _cached_hash(str(path), before)
        if _stamp(path) != before:
            raise ValueError('SO100 asset/source changed during verification')
        files[path.relative_to(root).as_posix()] = {'size_bytes': before[2], 'sha256': sha}
    return {'schema_version': 'so100-native-assets.v1', 'package_root': str(root),
            'urdf_path': str(urdf), 'joint_order': JOINTS, 'joint_limits_rad': [limits[name] for name in JOINTS],
            'files': files}


def verify_assets(expected):
    actual = asset_identity(Path(expected['package_root']) / 'assets', fresh=True)
    if actual != expected:
        raise ValueError('SO100 assets or official expert differ from frozen execution')
    return actual
