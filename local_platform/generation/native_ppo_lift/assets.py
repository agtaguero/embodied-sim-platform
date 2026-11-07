"""Fixed LiftPegUpright publications and independent task/model/scene identities."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, ASSET_TREES, _file, _regular
from ..native_ppo_ee.assets import NATIVE_SHA256 as EE_NATIVE_SHA256, dependency_identity
from ..source_replay_assets import validate_asset_references

MODES = {'pd_ee_delta_pose': {'recipe_id': 'maniskill.LiftPegUpright-v1.panda.ppo.pd_ee_delta_pose.v1',
                      'action_dimension': 7,
                      'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt',
                      'checkpoint_sha256': '4b0372fca3cf336f94ccb17a6e507890604ea0470dbc75e2a7971321afe83e95',
                      'checkpoint_bytes': 1134626,
                      'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json',
                      'metadata_sha256': 'a8b33321ae27e4b92434ce45f2124aa96d5e49ab4c4701b16a7dc9f6f70f5f28',
                      'metadata_bytes': 191843,
                      'metadata_git_blob': 'f9cd89b2c8b1dc94730f2872cea7536eb154eedc',
                      'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'},
 'pd_joint_delta_pos': {'recipe_id': 'maniskill.LiftPegUpright-v1.panda.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 8,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': 'b042c08a81736c33c1730dbe30898560d38833120f29563bd6ebc42e9aed0a95',
                        'checkpoint_bytes': 1135650,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': '18eb06e3a85677949cc3c69d8254cf91626f91f2132c3012a20aa26be71b93ad',
                        'metadata_bytes': 189683,
                        'metadata_git_blob': '8346baa333faa70127949b54d8cf0b5442e48f74',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'}}
NATIVE_SHA256 = {name: digest for name, digest in EE_NATIVE_SHA256.items()
                 if name not in {'envs/tasks/tabletop/pick_cube.py', 'envs/tasks/tabletop/pick_cube_cfgs.py'}}
NATIVE_SHA256.update({
    'sensors/camera.py': 'ebc56b515225a2ecf650160146197c4ee12e2726163a29653ab88466fc09697e',
    'utils/structs/render_camera.py': '2b5cacd02212896b0ae4056083d3ff9ead1802560eeb3dcedcddbf3c3e52830c',
    'utils/sapien_utils.py': 'c88b239e5e182cd622dce9338c4d73ec72dc744cb2e101e0d97f99b87e21b912',
    'envs/scene.py': '2e875f4a053fb5687bee3b7858716be3196bd8d6cae35fbf9ad110b031156fed',
    'envs/tasks/tabletop/lift_peg_upright.py': '3c8679d25368418edd3a7bd5d43d2122cdd209369350e91f8d471ab9f6fb8063',
    'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
    'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
    'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2'})


def initialization_dependency_identity(site, *, fresh=False):
    """Bind the installed transforms3d used by native euler2quat initialization."""
    distributions = [dist for dist in importlib.metadata.distributions(path=[str(site)])
                     if dist.metadata.get('Name', '').lower().replace('_', '-') == 'transforms3d']
    if len(distributions) != 1:
        raise ValueError('LiftPegUpright PPO transforms3d metadata is missing or ambiguous')
    dist = distributions[0]
    metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
    if len(metadata) != 1:
        raise ValueError('LiftPegUpright PPO transforms3d metadata path is ambiguous')
    module = site / 'transforms3d'
    if module.is_symlink() or not module.is_dir() or module.resolve() != module:
        raise ValueError('LiftPegUpright PPO transforms3d module is missing or linked')
    files = {}
    for path in sorted(module.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('LiftPegUpright PPO transforms3d contains a symbolic link')
        if path.is_file():
            value = _file(path, module, fresh)
            files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
    if not {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'} <= files.keys():
        raise ValueError('LiftPegUpright PPO transforms3d source is incomplete')
    return {'transforms3d': {'version': dist.version, 'module_root': str(module), 'files': files,
        'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}}


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official LiftPegUpright PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'LiftPegUpright-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('LiftPegUpright PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('LiftPegUpright PPO official metadata differs from its fixed revision')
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

    dependencies = (dependency_identity(package.parent, fresh=fresh)
                    if mode != 'pd_joint_delta_pos' else {})
    return {'schema_version': 'maniskill-official-ppo-lift-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies,
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('LiftPegUpright PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('LiftPegUpright PPO model, metadata, native source, IK/initialization dependency or scene assets changed')
    return actual
