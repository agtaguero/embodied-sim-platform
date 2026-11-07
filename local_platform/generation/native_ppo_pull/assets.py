"""Fixed PullCube publications and independent task/model/scene identities."""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, ASSET_TREES, _file, _regular
from ..native_ppo_ee.assets import NATIVE_SHA256 as EE_NATIVE_SHA256, dependency_identity
from ..source_replay_assets import validate_asset_references

MODES = {'pd_ee_delta_pos': {'recipe_id': 'maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pos.v1',
                     'action_dimension': 4,
                     'checkpoint_name': 'ppo_pd_ee_delta_pos_ckpt.pt',
                     'checkpoint_sha256': '76a7275c0c67adad46fcf32c98c0a7d7bb1397c9119b57b56f80a823292c60ad',
                     'checkpoint_bytes': 1137698,
                     'metadata_name': 'trajectory.none.pd_ee_delta_pos.physx_cuda.json',
                     'metadata_sha256': '56487cf86740dccd6ffcdce084a0049abb847d6f7390e0cf6dd25a1fa77d17fc',
                     'metadata_bytes': 192342,
                     'metadata_git_blob': '8ad025752d95cb0d8f243ceec8fc9960cbdfbf09',
                     'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'},
 'pd_ee_delta_pose': {'recipe_id': 'maniskill.PullCube-v1.panda.ppo.pd_ee_delta_pose.v1',
                      'action_dimension': 7,
                      'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt',
                      'checkpoint_sha256': '796b1a1a8930da1e95198e26163d87d3a09b19622ffaadc6581ad826e91e0c8d',
                      'checkpoint_bytes': 1140770,
                      'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json',
                      'metadata_sha256': '3726932dda702b509259295e219b4bdbd74102258622ed76595d40cbb725b679',
                      'metadata_bytes': 193062,
                      'metadata_git_blob': 'a6a7404937ea1cff5dffa65a6877667df161a400',
                      'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'},
 'pd_joint_delta_pos': {'recipe_id': 'maniskill.PullCube-v1.panda.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 8,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': 'fe27ff2ebfc09becf70adf22ccf96f5b336f158408700c155b410dd93a32953a',
                        'checkpoint_bytes': 1141794,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': '99ee6a8058e9e087df6d0763ddfd5efd4bde6f624554af1f761340bdfdc7f3a9',
                        'metadata_bytes': 195582,
                        'metadata_git_blob': '835f1e58e0e614a45261f5751ef3b81b1085d184',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'}}
NATIVE_SHA256 = {name: digest for name, digest in EE_NATIVE_SHA256.items()
                 if name not in {'envs/tasks/tabletop/pick_cube.py', 'envs/tasks/tabletop/pick_cube_cfgs.py'}}
NATIVE_SHA256.update({
    'envs/tasks/tabletop/pull_cube.py': '8aad0889a6dc40f693299467da01f42efea396a7b7889027d74c182a4a82723f',
    'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
    'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
})


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official PullCube PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'PullCube-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('PullCube PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('PullCube PPO official metadata differs from its fixed revision')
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
    return {'schema_version': 'maniskill-official-ppo-pull-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('PullCube PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('PullCube PPO model, metadata, native source, IK dependency or scene assets changed')
    return actual
