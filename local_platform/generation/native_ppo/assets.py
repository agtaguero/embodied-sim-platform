"""Fixed official policy bytes, native source and Panda scene asset identity."""
from __future__ import annotations

import functools
import hashlib
from pathlib import Path
import xml.etree.ElementTree as ET

from ..source_replay_assets import validate_asset_references

REVISION = 'd674485bbffdd533914e52d272fdda34c0515608'
CHECKPOINT_SHA256 = '78959417279892d73e4ed5930a6d8de8626a24eee0ec553dfc6af61391b0b356'
CHECKPOINT_BYTES = 1156130
METADATA_SHA256 = 'f6bb8a6a94ff165fdcb65e6a47cd8c3f6ac8fa01d0ae77bc05613b88e27916d1'
METADATA_BYTES = 190445
METADATA_NAME = 'trajectory.none.pd_joint_delta_pos.physx_cuda.json'
SOURCE_SHA256 = 'ffe4f019513de92d2d2e6638126422865bf24e06390f77df68e71a1d2e237f77'
SOURCE_RELATIVE = 'examples/baselines/ppo/ppo_fast.py'
NATIVE_SHA256 = {'envs/tasks/tabletop/pick_cube.py': '6f881f11151bd124a4ec6d1189e86e20b17d366aa1cbcc6e2f751f1f5bb03ed1', 'envs/tasks/tabletop/pick_cube_cfgs.py': '9ecd1b870ea7ac9125491f671abb866040b2cde00982ae277761eb6841c8e40d', 'envs/sapien_env.py': '459196c275764eaf53ccba8e154e3207036399e54c8bdd45f9e7d0919970464b', 'agents/base_agent.py': '64b0c9f45577ef842ae41449af36529e476ad68d26e726de5c9d858496f8824d', 'agents/robots/panda/panda.py': '2a98a2133b49e5a94a83d05019c0ab833ad6767f85ff1bf66265cd9247cb0fda', 'agents/controllers/base_controller.py': 'a39aa1ec3666ccca4820d0c8c42d3422b266a5a2561c0ca38ab34e42a9d5c249', 'agents/controllers/pd_joint_pos.py': 'ce05feb05c4370ec2be58c60465082dde15fd97e6398a187a648a5e932a4d58e', 'utils/common.py': '2ae6b0332840befccb166858b7e1b54f701e6b37b32fcaefed1973eb71643aae', 'utils/gym_utils.py': '66f56909b8b913014fba394c2348e4948d87855ab6a81a89597bfca61a4ef325', 'utils/structs/pose.py': 'f5578775b35bbd23c8cdcf5384467443a8921ce70120e0495fb06ed5481104f9', 'utils/structs/actor.py': 'dacf82803b63928a4317f400adfb7766cb7863d914058acbe226c47c90f28f24', 'utils/structs/link.py': '1a98bbeb8f6b06d0e8a4e7b08f13a0235e975cd28f08493950f4d32c6c532bcc', 'utils/geometry/rotation_conversions.py': '1a68afa09de99970954433ef651c5e97e44fd46febb0b2d16c561ad954c77eef', 'utils/scene_builder/table/scene_builder.py': '251d40544a4cc3cbcdd7a8fb81835a898d165330ce819fcf2a9a7fab6c309d3a', 'utils/building/ground.py': '61a56df7141fb2a1b41918ca59ed28d5eee974fce637e3cdf0540e77375aae05'}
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


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model = _file(runtime / '.models/maniskill-ppo' / REVISION / 'PickCube-v1/ppo_pd_joint_delta_pos_ckpt.pt', runtime, fresh)
    if source['sha256'] != SOURCE_SHA256 or model['sha256'] != CHECKPOINT_SHA256 or model['size_bytes'] != CHECKPOINT_BYTES:
        raise ValueError('PPO official source or checkpoint differs from the fixed release')
    metadata = _file(Path(model['path']).with_name(METADATA_NAME), runtime, fresh)
    if metadata['sha256'] != METADATA_SHA256 or metadata['size_bytes'] != METADATA_BYTES:
        raise ValueError('PPO official metadata differs from the fixed revision')
    native_sources = {name: _file(package / name, package, fresh) for name in NATIVE_SHA256}
    if any(native_sources[name]['sha256'] != expected for name, expected in NATIVE_SHA256.items()):
        raise ValueError('PPO native source differs from official ManiSkill 3.0.1')
    trees = {}
    for name, relative in ASSET_TREES.items():
        root = package / relative
        if root.is_symlink() or not root.is_dir() or root.resolve() != root:
            raise ValueError('PPO scene asset directory is missing or linked')
        files = {}
        for path in sorted(root.rglob('*')):
            if path.is_symlink():
                raise ValueError('PPO scene asset tree contains a symbolic link')
            if path.is_file():
                value = _file(path, root, fresh)
                files[path.relative_to(root).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
        if not files:
            raise ValueError('PPO scene asset tree is empty')
        trees[name] = {'root': str(root), 'files': files}
    robot = package / ASSET_TREES['panda']
    urdf = _regular(robot / 'panda_v2.urdf', robot)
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
            resources.append(_regular(robot / ref, robot))
    validate_asset_references(resources, robot)
    for key, filename in [('table', 'table.glb'), ('ground', 'grid_texture.png')]:
        root = Path(trees[key]['root'])
        validate_asset_references([_regular(root / filename, root)], root)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    return {'schema_version': 'maniskill-official-ppo-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'source': source, 'checkpoint': model, 'metadata': metadata, 'checkpoint_revision': REVISION,
            'native_sources': native_sources, 'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu}


def verify_assets(expected):
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if actual != expected:
        raise ValueError('PPO assets, source or checkpoint differ from frozen execution')
    return actual
