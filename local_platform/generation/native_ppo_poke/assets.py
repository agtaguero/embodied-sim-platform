"""Fixed PokeCube publications and independent task/model/scene identities."""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, ASSET_TREES, _file, _regular
from ..native_ppo_ee.assets import NATIVE_SHA256 as EE_NATIVE_SHA256, dependency_identity
from ..source_replay_assets import validate_asset_references

MODES = {'pd_ee_delta_pos': {'recipe_id': 'maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pos.v1',
                     'action_dimension': 4,
                     'checkpoint_name': 'ppo_pd_ee_delta_pos_ckpt.pt',
                     'checkpoint_sha256': 'c78517e7ac9e35dddee010f59863baabda4ba48f6533194d68682d750bc3a94d',
                     'checkpoint_bytes': 1176610,
                     'metadata_name': 'trajectory.none.pd_ee_delta_pos.physx_cuda.json',
                     'metadata_sha256': '2d800e6871ef90d61ad21ac7ed9b983366eba4da0876231bd41e13945ddfee10',
                     'metadata_bytes': 143222,
                     'metadata_git_blob': '59609090a1a21f626b73ad41145f29749f4fcbf0',
                     'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'},
 'pd_ee_delta_pose': {'recipe_id': 'maniskill.PokeCube-v1.panda.ppo.pd_ee_delta_pose.v1',
                      'action_dimension': 7,
                      'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt',
                      'checkpoint_sha256': 'b2debaac06733bd671bca60655c325ca19ff75f4c8a1dfc14c60f6306df84ed2',
                      'checkpoint_bytes': 1179682,
                      'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json',
                      'metadata_sha256': 'cbe4b9f6b0c570833f817630008d19f6c6e771a2f08d2b113955327f4833d803',
                      'metadata_bytes': 109683,
                      'metadata_git_blob': '5300dd6e9357f904131ce36c02cfaabf532c819d',
                      'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'},
 'pd_joint_delta_pos': {'recipe_id': 'maniskill.PokeCube-v1.panda.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 8,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': 'eeb259372a0ae295221f119ab0b618e6f1b1da9286e0c1b2486ea1420cdc10d5',
                        'checkpoint_bytes': 1180706,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': '82901a1a643a919882187c6bcaf3d5d647747914dc2fd0ab3b07da44ebef89e3',
                        'metadata_bytes': 183400,
                        'metadata_git_blob': '30460df785b5a489360f1cfe512da2af41ecaf85',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'}}
NATIVE_SHA256 = {name: digest for name, digest in EE_NATIVE_SHA256.items()
                 if name not in {'envs/tasks/tabletop/pick_cube.py', 'envs/tasks/tabletop/pick_cube_cfgs.py'}}
NATIVE_SHA256.update({'envs/tasks/tabletop/poke_cube.py': 'd44ba52e03747e8acc9739ef0b7e871e482b79a7072fdcb26ebaa70690f8a0ed',
 'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
 'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
 'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2',
 'envs/utils/randomization/__init__.py': 'ea9f5747dc0d7dde790a7ee5170f38ae78ec2e9dde24969afbddcc617e65fc89',
 'envs/utils/randomization/pose.py': 'f4f3e0f90328ac755eddf5787b74fe05162ed04ffc22d718f6b1d657f8e8ea2d'})


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official PokeCube PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'PokeCube-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('PokeCube PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('PokeCube PPO official metadata differs from its fixed revision')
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
    return {'schema_version': 'maniskill-official-ppo-poke-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('PokeCube PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('PokeCube PPO model, metadata, native source, IK dependency or scene assets changed')
    return actual
