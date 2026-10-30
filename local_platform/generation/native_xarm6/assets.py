"""Fixed official xArm6 sources and the external robot/table/ground asset closure."""
from __future__ import annotations

import functools
import hashlib
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from ..source_replay_assets import validate_asset_references

ARM_JOINTS = [f'joint{i}' for i in range(1, 7)]
FINGER_JOINTS = ['left_outer_knuckle_joint', 'right_outer_knuckle_joint']
PASSIVE_JOINTS = ['left_inner_knuckle_joint', 'right_inner_knuckle_joint',
                  'left_inner_finger_joint', 'right_inner_finger_joint']
COMMAND_JOINTS = ARM_JOINTS + ['right_outer_knuckle_joint']
SOLVERS = {'PickCube-v1': 'pick_cube', 'PushCube-v1': 'push_cube',
           'StackCube-v1': 'stack_cube', 'PlugCharger-v1': 'plug_charger'}
PACKAGE_TREES = {'table': 'utils/scene_builder/table/assets', 'ground': 'utils/building/assets'}
# Reviewed against the official v3.0.1 source; filled with literal hashes below.
SOURCE_SHA256 = {'examples/motionplanning/xarm6/run.py': 'c9e8e75146acca59576585a9583f64b2f76380cf28f53c0655f636e245d0c522',
 'examples/motionplanning/xarm6/solutions/__init__.py': '72c260f364e3a30e4cb18110118f3a11374fa11e7db39e4ac12838c5a115cb2d',
 'examples/motionplanning/xarm6/motionplanner.py': '70fbc97abe6240f66a8570aba11ca7bfcfd829872ac75145f27ac0752d5a19cb',
 'examples/motionplanning/base_motionplanner/motionplanner.py': 'e0ca3ebdde9901e9a7699873941f4c72e9293fcb54f106fdde147201a6d03bfb',
 'examples/motionplanning/base_motionplanner/utils.py': 'b9e4b46f8fa05fd967b2fa9eb77eb5b448bc4b972fe0b8aaef505637e7de1195',
 'examples/motionplanning/two_finger_gripper/motionplanner.py': 'a4797dfe3f52103c5700b3a006672aa789cb96dfb6f414fd8b7b799c84f47667',
 'agents/robots/xarm6/xarm6_robotiq.py': '119dfe2fa872b048fed67b03a5de2ac04a8fc1e982319d9a87ba816f1663808c',
 'agents/controllers/pd_joint_pos.py': 'ce05feb05c4370ec2be58c60465082dde15fd97e6398a187a648a5e932a4d58e',
 'agents/controllers/base_controller.py': 'a39aa1ec3666ccca4820d0c8c42d3422b266a5a2561c0ca38ab34e42a9d5c249',
 'agents/controllers/passive_controller.py': 'd5c669ef9f0056e001be058ecc27a0b816db07cc09ea117f72a37e93fbf1e4ac',
 'utils/scene_builder/table/scene_builder.py': '251d40544a4cc3cbcdd7a8fb81835a898d165330ce819fcf2a9a7fab6c309d3a',
 'utils/building/ground.py': '61a56df7141fb2a1b41918ca59ed28d5eee974fce637e3cdf0540e77375aae05',
 'envs/tasks/tabletop/pick_cube_cfgs.py': '9ecd1b870ea7ac9125491f671abb866040b2cde00982ae277761eb6841c8e40d',
 'examples/motionplanning/xarm6/solutions/pick_cube.py': '57bd09a6a5f58667317a249c3ea5951daa88f55d6a88a1cb0c7607862112b184',
 'envs/tasks/tabletop/pick_cube.py': '6f881f11151bd124a4ec6d1189e86e20b17d366aa1cbcc6e2f751f1f5bb03ed1',
 'examples/motionplanning/xarm6/solutions/push_cube.py': 'cbdcc56dccd05559b5babe288664f19b07d75c835526e796400c751581a8944e',
 'envs/tasks/tabletop/push_cube.py': '8ae1536c13fae2fe8f5c84be0c60ff40a6acd625e738dfafc056ec333a16e0d8',
 'examples/motionplanning/xarm6/solutions/stack_cube.py': 'f906854ee65043cf4b2463fe9a3bb3d692d02ebe2ba51e829aab84d0a77c2f66',
 'envs/tasks/tabletop/stack_cube.py': 'ff14d7a4a1822da564f3bdbdbd95a7486cbc3832f722e8f18a80421a8fc8b697',
 'examples/motionplanning/xarm6/solutions/plug_charger.py': '584eb48c6a4ff1547278f45c1f15afab16e2dd75f1003b3da5e617857c71758e',
 'envs/tasks/tabletop/plug_charger.py': '13b08f30d4975185fdfa42380ab160f86624419e5d2e0749b3a845c92d81278c'}


def _hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


@functools.lru_cache(maxsize=1024)
def _cached_hash(path, stamp):
    return _hash(Path(path))


def _regular(path, root):
    if (not path.is_relative_to(root) or path.resolve() != path
            or any(p.is_symlink() for p in [path, *path.parents])):
        raise ValueError('xArm6 asset/source paths cannot escape or use symbolic links')
    if not path.is_file():
        raise ValueError('Missing xArm6 asset/source: ' + str(path))
    return path


def _file_identity(path, root, fresh):
    _regular(path, root)
    before = _stamp(path)
    sha = _hash(path) if fresh else _cached_hash(str(path), before)
    if _stamp(path) != before:
        raise ValueError('xArm6 asset/source changed during verification')
    return {'size_bytes': before[2], 'sha256': sha}


def _tree(root, fresh):
    if root.is_symlink() or not root.is_dir() or root.resolve() != root:
        raise ValueError('Missing or linked xArm6 asset directory: ' + str(root))
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Linked xArm6 asset file')
        if path.is_file():
            files[path.relative_to(root).as_posix()] = _file_identity(path, root, fresh)
    if not files:
        raise ValueError('Empty xArm6 asset directory')
    return {'root': str(root), 'files': files}


def asset_identity(asset_root, package_asset_root, *, fresh=False):
    asset_root = Path(asset_root).absolute()
    package = Path(package_asset_root).absolute().parent
    robot = asset_root / 'data/robots/xarm6'
    if robot.with_name(robot.name + '.sim-platform-incomplete').exists() or (robot / '.sim-platform-incomplete').exists():
        raise ValueError('Incomplete xArm6 robot assets')
    urdf = _regular(robot / 'xarm6_robotiq.urdf', robot)
    _regular(urdf.with_suffix('.srdf'), robot)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('xArm6 URDF exceeds parsing budget')
    try:
        tree = ET.parse(urdf)
        active = [j for j in tree.findall('joint') if j.get('type') != 'fixed']
        names = [j.get('name') for j in active]
        if (set(names) != set(ARM_JOINTS + FINGER_JOINTS + PASSIVE_JOINTS)
                or len(names) != 12 or any(j.get('type') != 'revolute' for j in active)):
            raise ValueError('xArm6 requires the twelve reviewed revolute joints')
        limits = {j.get('name'): [float(j.find('limit').get('lower')), float(j.find('limit').get('upper'))]
                  for j in active}
    except (ET.ParseError, TypeError, AttributeError) as exc:
        raise ValueError('Invalid xArm6 URDF') from exc
    if any(not all(math.isfinite(v) for v in pair) or pair[0] >= pair[1] for pair in limits.values()):
        raise ValueError('Invalid xArm6 joint limits')
    resources = []
    for node in tree.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('Invalid xArm6 robot resource URI')
            resources.append(_regular(robot / ref, robot))
    validate_asset_references(resources, robot)
    roots = {'robot': robot, **{key: package / value for key, value in PACKAGE_TREES.items()}}
    trees = {key: _tree(path, fresh) for key, path in roots.items()}
    for key, name in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        validate_asset_references([_regular(roots[key] / name, roots[key])], roots[key])
    sources = {name: _file_identity(package / name, package, fresh) for name in SOURCE_SHA256}
    if any(sources[name]['sha256'] != expected for name, expected in SOURCE_SHA256.items()):
        raise ValueError('xArm6 source differs from official ManiSkill 3.0.1')
    return {'schema_version': 'xarm6-native-assets.v1', 'asset_root': str(asset_root),
            'package_root': str(package), 'urdf_path': str(urdf),
            'joint_limits_rad': limits, 'command_joint_order': COMMAND_JOINTS,
            'trees': trees, 'sources': sources}


def verify_assets(expected):
    actual = asset_identity(expected['asset_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if actual != expected:
        raise ValueError('xArm6 assets or official expert differ from frozen execution')
    return actual
