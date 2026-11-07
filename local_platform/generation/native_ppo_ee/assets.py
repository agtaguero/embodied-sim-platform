"""Fixed EE-policy release and the installed controller/IK/scene identities."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import (REVISION, SOURCE_RELATIVE, SOURCE_SHA256,
    NATIVE_SHA256 as BASE_NATIVE_SHA256, ASSET_TREES, _file, _regular)
from ..source_replay_assets import validate_asset_references

MODES = {'pd_ee_delta_pos': {'recipe_id': 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1', 'action_dimension': 4, 'checkpoint_name': 'ppo_pd_ee_delta_pos_ckpt.pt', 'checkpoint_sha256': '0b17b5ed9690ccf83111d0f09af8d1599f69ee7ba0077e1aac48814ac78ce99c', 'checkpoint_bytes': 1152034, 'metadata_name': 'trajectory.none.pd_ee_delta_pos.physx_cuda.json', 'metadata_sha256': '4665c6a9cdb342f13c348de2315995905109ae41246355bec8cbfbac108d9661', 'metadata_bytes': 192132, 'metadata_git_blob': 'f51ac0053e5a702f3da4ff7ccd48c17e9bc23001', 'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e', 'frame': 'root_translation', 'controller_class': 'PDEEPosController'}, 'pd_ee_delta_pose': {'recipe_id': 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pose.v1', 'action_dimension': 7, 'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt', 'checkpoint_sha256': '5b7c5d2da3e1651e0ba8f2ab64bc848e68ae683cdebca99d1c3ebc3a83723e9e', 'checkpoint_bytes': 1155106, 'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json', 'metadata_sha256': '920fe2fc06c0a5efd879e1735e6b5e3710293fd05af9b52f5caa5e4b97226d5a', 'metadata_bytes': 191461, 'metadata_git_blob': 'c455ef2c577e89f9214067cc5e48c78e64b8cd39', 'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e', 'frame': 'root_translation:root_aligned_body_rotation', 'controller_class': 'PDEEPoseController'}}
NATIVE_SHA256 = {**BASE_NATIVE_SHA256,
    'agents/controllers/pd_ee_pose.py': '318110fe18cb879eae00ca106f0117eed94679b79ee00ee226bacd38e4755f97',
    'agents/controllers/utils/kinematics.py': '9e83b6f5bf63c4f54a88a85bd4ba1a4dcf728bd88c154df92b9d9dfe3df14408'}
# The installed implementation is pytorch-kinematics 0.7.6, not an assumed
# pytorch_kinematics_ms fork. Freeze actual code/binaries and distribution data.
DEPENDENCIES = {'pytorch-kinematics': 'pytorch_kinematics', 'lxml': 'lxml',
                'pytorch-seed': 'pytorch_seed', 'arm-pytorch-utilities': 'arm_pytorch_utilities',
                'pyyaml': 'yaml'}
DEPENDENCY_METADATA = ('numpy', 'torch', 'matplotlib', 'absl-py')


def dependency_identity(site, *, fresh=False):
    distributions = {}
    for dist in importlib.metadata.distributions(path=[str(site)]):
        name = dist.metadata.get('Name', '').lower().replace('_', '-')
        if name in {*DEPENDENCIES, *DEPENDENCY_METADATA}:
            if name in distributions:
                raise ValueError('EE PPO has duplicate installed IK dependency metadata')
            distributions[name] = dist
    result = {}
    for name in (*DEPENDENCIES, *DEPENDENCY_METADATA):
        if name not in distributions:
            raise ValueError('EE PPO IK dependency is missing: ' + name)
        dist = distributions[name]
        metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
        if len(metadata) != 1:
            raise ValueError('EE PPO IK dependency metadata path is ambiguous: ' + name)
        item = {'version': dist.version, 'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}
        if name in DEPENDENCIES:
            module = site / DEPENDENCIES[name]
            if module.is_symlink() or not module.is_dir() or module.resolve() != module:
                raise ValueError('EE PPO IK module is missing or linked: ' + name)
            files = {}
            for path in sorted(module.rglob('*')):
                if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
                    continue
                if path.is_symlink():
                    raise ValueError('EE PPO IK dependency contains a symbolic link')
                if path.is_file():
                    value = _file(path, module, fresh)
                    files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
            if not files:
                raise ValueError('EE PPO IK dependency code is empty')
            item.update(module_root=str(module), files=files)
        result[name] = item
    return result


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official EE PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'PickCube-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('EE PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('EE PPO official metadata differs from its fixed revision')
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

    dependencies = dependency_identity(package.parent, fresh=fresh)
    return {'schema_version': 'maniskill-official-ppo-ee-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('EE PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('EE PPO model, metadata, native source, IK dependency or scene assets changed')
    return actual
