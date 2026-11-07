"""Fixed StackCube publications and independent task/model/scene identities."""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, ASSET_TREES, _file, _regular
from ..native_ppo_ee.assets import dependency_identity
from ..source_replay_assets import validate_asset_references

MODES = {'pd_ee_delta_pos': {'recipe_id': 'maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pos.v1',
                     'action_dimension': 4,
                     'checkpoint_name': 'ppo_pd_ee_delta_pos_ckpt.pt',
                     'checkpoint_sha256': 'ab2525bf1ead6930e5344c8ff08ed3292698a7ce34a056dfdce1690b3ea92e52',
                     'checkpoint_bytes': 1164322,
                     'metadata_name': 'trajectory.none.pd_ee_delta_pos.physx_cuda.json',
                     'metadata_sha256': '3b1cc7a591f0330d5b32ac319aa002116d043dfa84436e75472a6efdaa2f37bd',
                     'metadata_bytes': 169636,
                     'metadata_git_blob': '3b40f11c61fdcdc57fcb7b3e462cca7e2582b9f5',
                     'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                     'frame': 'root_translation',
                     'controller_class': 'PDEEPosController'},
 'pd_ee_delta_pose': {'recipe_id': 'maniskill.StackCube-v1.panda_wristcam.ppo.pd_ee_delta_pose.v1',
                      'action_dimension': 7,
                      'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt',
                      'checkpoint_sha256': 'c97bbcafa3e689631b1d243552835de3392fb0f0b6343e4f2ae2deeac2b51563',
                      'checkpoint_bytes': 1167394,
                      'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json',
                      'metadata_sha256': '88373dce9b6cc914f047b4194f2175b9f8819c6e9ae45972dfd2aaa1616dfe4f',
                      'metadata_bytes': 188071,
                      'metadata_git_blob': 'ff6bcc0505657939c11f317c495f9cbf75252dac',
                      'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                      'frame': 'root_translation:root_aligned_body_rotation',
                      'controller_class': 'PDEEPoseController'},
 'pd_joint_delta_pos': {'recipe_id': 'maniskill.StackCube-v1.panda_wristcam.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 8,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': '680031c3f423bfab33f52547cac89ecf36f1300d5e585151596f3cd52d5a4ca7',
                        'checkpoint_bytes': 1168418,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': 'f2c5418a04ffca6455f6b145190c8f440051d30aeba56ec511e1d8f8f6e06c04',
                        'metadata_bytes': 178068,
                        'metadata_git_blob': 'c74fa73dbafac7b6e5bb1885cc7efa96096cbadf',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e'}}
NATIVE_SHA256 = {'envs/sapien_env.py': '459196c275764eaf53ccba8e154e3207036399e54c8bdd45f9e7d0919970464b',
 'agents/base_agent.py': '64b0c9f45577ef842ae41449af36529e476ad68d26e726de5c9d858496f8824d',
 'agents/robots/panda/panda.py': '2a98a2133b49e5a94a83d05019c0ab833ad6767f85ff1bf66265cd9247cb0fda',
 'agents/controllers/base_controller.py': 'a39aa1ec3666ccca4820d0c8c42d3422b266a5a2561c0ca38ab34e42a9d5c249',
 'agents/controllers/pd_joint_pos.py': 'ce05feb05c4370ec2be58c60465082dde15fd97e6398a187a648a5e932a4d58e',
 'utils/common.py': '2ae6b0332840befccb166858b7e1b54f701e6b37b32fcaefed1973eb71643aae',
 'utils/gym_utils.py': '66f56909b8b913014fba394c2348e4948d87855ab6a81a89597bfca61a4ef325',
 'utils/structs/pose.py': 'f5578775b35bbd23c8cdcf5384467443a8921ce70120e0495fb06ed5481104f9',
 'utils/structs/actor.py': 'dacf82803b63928a4317f400adfb7766cb7863d914058acbe226c47c90f28f24',
 'utils/structs/link.py': '1a98bbeb8f6b06d0e8a4e7b08f13a0235e975cd28f08493950f4d32c6c532bcc',
 'utils/geometry/rotation_conversions.py': '1a68afa09de99970954433ef651c5e97e44fd46febb0b2d16c561ad954c77eef',
 'utils/scene_builder/table/scene_builder.py': '251d40544a4cc3cbcdd7a8fb81835a898d165330ce819fcf2a9a7fab6c309d3a',
 'utils/building/ground.py': '61a56df7141fb2a1b41918ca59ed28d5eee974fce637e3cdf0540e77375aae05',
 'envs/tasks/tabletop/stack_cube.py': 'ff14d7a4a1822da564f3bdbdbd95a7486cbc3832f722e8f18a80421a8fc8b697',
 'agents/robots/panda/panda_wristcam.py': '792c3ae7609a03cd987deb42a9ab0718071491a27f6972628c99bab476662b24',
 'agents/controllers/pd_ee_pose.py': '318110fe18cb879eae00ca106f0117eed94679b79ee00ee226bacd38e4755f97',
 'agents/controllers/utils/kinematics.py': '9e83b6f5bf63c4f54a88a85bd4ba1a4dcf728bd88c154df92b9d9dfe3df14408',
 'envs/utils/randomization/__init__.py': 'ea9f5747dc0d7dde790a7ee5170f38ae78ec2e9dde24969afbddcc617e65fc89',
 'envs/utils/randomization/common.py': '05ee2540bbf93514c7106256849d1f0930c779545f7e07cef3f4c437b73afe7c',
 'envs/utils/randomization/pose.py': 'f4f3e0f90328ac755eddf5787b74fe05162ed04ffc22d718f6b1d657f8e8ea2d',
 'envs/utils/randomization/samplers.py': 'ef75d0bd35420f34caa493125c90d93002a94471d21b746538be9504c4a1f504',
 'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
 'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
 'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2',
 'sensors/camera.py': 'ebc56b515225a2ecf650160146197c4ee12e2726163a29653ab88466fc09697e',
 'utils/structs/render_camera.py': '2b5cacd02212896b0ae4056083d3ff9ead1802560eeb3dcedcddbf3c3e52830c'}


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official StackCube PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'StackCube-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('StackCube PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('StackCube PPO official metadata differs from its fixed revision')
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
    urdf = _regular(robot / 'panda_v3.urdf', robot)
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
    return {'schema_version': 'maniskill-official-ppo-stack-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_uid': 'panda_wristcam', 'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('StackCube PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('StackCube PPO model, metadata, native source, IK dependency or scene assets changed')
    return actual
