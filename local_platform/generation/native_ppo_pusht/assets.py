"""Fixed official PushT publications, PandaStick resources and execution sources."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, _file, _regular
from ..native_ppo_ee.assets import dependency_identity
from ..source_replay_assets import validate_asset_references
from .historical_ik import source_identity as position_controller_identity

MODES = {'pd_ee_delta_pos': {'recipe_id': 'maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pos.v2',
                     'action_dimension': 3,
                     'checkpoint_name': 'ppo_pd_ee_delta_pos_ckpt.pt',
                     'checkpoint_sha256': '310ca96750e285573a424dca270a732bccd74bf44f09f26e0fe81016899aa340',
                     'checkpoint_bytes': 1128482,
                     'metadata_name': 'trajectory.none.pd_ee_delta_pos.physx_cuda.json',
                     'metadata_sha256': 'dc484d9b255a98a5e9864f7433e5bb00c795c04ca9e6919ed778ab3521fd1514',
                     'metadata_bytes': 167661,
                     'metadata_git_blob': 'b5535357c77c51e98ec38c78d4a72d610d681679',
                     'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                     'controller_class': 'PDEEPosController',
                     'frame': 'root_translation'},
 'pd_ee_delta_pose': {'recipe_id': 'maniskill.PushT-v1.panda_stick.ppo.pd_ee_delta_pose.v1',
                      'action_dimension': 6,
                      'checkpoint_name': 'ppo_pd_ee_delta_pose_ckpt.pt',
                      'checkpoint_sha256': '86f00ce334ac3949c63bd0e74db0a25af0743f7f5d2401498edbfe0df2070afe',
                      'checkpoint_bytes': 1131554,
                      'metadata_name': 'trajectory.none.pd_ee_delta_pose.physx_cuda.json',
                      'metadata_sha256': 'c6603b790338a5170837f3e31567441d0e9220cd60021d38ce4d8fff86999692',
                      'metadata_bytes': 136778,
                      'metadata_git_blob': 'b867da5c6726f918459145833225c52c2130ee32',
                      'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                      'controller_class': 'PDEEPoseController',
                      'frame': 'root_translation:root_aligned_body_rotation'},
 'pd_joint_delta_pos': {'recipe_id': 'maniskill.PushT-v1.panda_stick.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 7,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': '80d76a22a2bd55643979523bcae90c127dc65a5909ae7b0274f8866c80d308c3',
                        'checkpoint_bytes': 1132578,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': 'f4e7488edf0b98f2127b9356c1e6561fc0f272c893033c6305b14e6ff8f0b5cc',
                        'metadata_bytes': 191546,
                        'metadata_git_blob': '4462cbbe661d4997d45ad7e432e1c4fe3d25dac8',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                        'controller_class': 'PDJointPosController'}}
NATIVE_SHA256 = {'envs/sapien_env.py': '459196c275764eaf53ccba8e154e3207036399e54c8bdd45f9e7d0919970464b',
 'agents/base_agent.py': '64b0c9f45577ef842ae41449af36529e476ad68d26e726de5c9d858496f8824d',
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
 'agents/controllers/pd_ee_pose.py': '318110fe18cb879eae00ca106f0117eed94679b79ee00ee226bacd38e4755f97',
 'agents/controllers/utils/kinematics.py': '9e83b6f5bf63c4f54a88a85bd4ba1a4dcf728bd88c154df92b9d9dfe3df14408',
 'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
 'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
 'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2',
 'sensors/camera.py': 'ebc56b515225a2ecf650160146197c4ee12e2726163a29653ab88466fc09697e',
 'utils/structs/render_camera.py': '2b5cacd02212896b0ae4056083d3ff9ead1802560eeb3dcedcddbf3c3e52830c',
 'utils/sapien_utils.py': 'c88b239e5e182cd622dce9338c4d73ec72dc744cb2e101e0d97f99b87e21b912',
 'envs/scene.py': '2e875f4a053fb5687bee3b7858716be3196bd8d6cae35fbf9ad110b031156fed',
 'envs/tasks/tabletop/push_t.py': '8d72c32f1d5c6bae4b661098dbd25a3b415016f35dfb0be7124e13bcf40c4561',
 'agents/robots/panda/panda_stick.py': '3404d5e702e6f0ff5fc4f1002bb9e8c9f55677082559b871c5cfb805456ab2bd',
 'utils/structs/types.py': '86451c45e986ce7f789e01edecaa9ba6c3f89a08c3960ddb212ca0cf4499e156'}
ROBOT_SHA256 = {'assets/robots/panda/franka_description/meshes/collision/hand.stl': '94493e94f30fe940f2c8ca2f155c3bbe67bbff406d3edf5e261670d2f0f6e2ed',
 'assets/robots/panda/franka_description/meshes/collision/link0.stl': 'dfc6d94330de8ddb005b311bfdba9f3b8e1aa7c256b71592ee7ff32cb9a9a5aa',
 'assets/robots/panda/franka_description/meshes/collision/link1.stl': 'e41a39a94108fcf56aacff603fc91ec80541f4c1af17b51a0de5617f5566e6d2',
 'assets/robots/panda/franka_description/meshes/collision/link2.stl': '370f7605a0fae3529db169ded50f52f171024aa792d4d773bc84197301f6a039',
 'assets/robots/panda/franka_description/meshes/collision/link3.stl': '0a8d638b9349c6c0eefc4e888636ac4838c4b27170f18a51699321118af709c1',
 'assets/robots/panda/franka_description/meshes/collision/link4.stl': '0180ebb5772ec9840cb049750cffb29a9ddc90311752a16ea34757782ef9e48d',
 'assets/robots/panda/franka_description/meshes/collision/link5.stl': 'dd17e688c7870e722283525879643d53a74c0024d328b0e14b034b54c8b6c31a',
 'assets/robots/panda/franka_description/meshes/collision/link6.stl': '20b768e99a0e0440b5754dcca108016434e57937cc356acd9c352ccd3cb27f77',
 'assets/robots/panda/franka_description/meshes/collision/link7.stl': '92ac6afcf7574c034d3170d8a68e95ac9048ab9d0dd5bbd8311b86e551b9ab1c',
 'assets/robots/panda/franka_description/meshes/visual/hand.glb': '3c2de5514714f7f8232a51b008eadb2eb421d290bfdc7341e5a12887cb70b661',
 'assets/robots/panda/franka_description/meshes/visual/link0.glb': '672626c2bbf38cd2ea28837e5dafdc2f264959761200177e9e256d532b9be4f9',
 'assets/robots/panda/franka_description/meshes/visual/link1.glb': '8376fac9a80cd04767a3749a723a68809c5b85fe34110f056e83b9c984c1f052',
 'assets/robots/panda/franka_description/meshes/visual/link2.glb': 'bbab9909c2b0572d256cd60e6a9c1b63ca9b55047ac3da7124a99b8b1fe6b8fc',
 'assets/robots/panda/franka_description/meshes/visual/link3.glb': 'f904d2d91255086a5706ca9c039cac62de4b7877b4a91b8ef387f461b9fa915b',
 'assets/robots/panda/franka_description/meshes/visual/link4.glb': '3e301a20f05f81d007741c2f8e199452a705ec4a489b729ff389ef14769c2283',
 'assets/robots/panda/franka_description/meshes/visual/link5.glb': '80d620e7d92b38a90a9ff2536e2d278cf2d0fa665f6bf4982e7069589b5cbb02',
 'assets/robots/panda/franka_description/meshes/visual/link6.glb': '20f04024218fdafdf41926143e9038b970e27f0c84f574d34c2dd05df6a7a74f',
 'assets/robots/panda/franka_description/meshes/visual/link7.glb': 'a207703b9d6d28c186949619e5c424072ee8331b8d51d6256ace975816a94a15',
 'assets/robots/panda/panda_stick.urdf': 'b29dc3ced2df06792af4cce993ae6656512415c1264a6613c0ee6f56cee32e17'}
SCENE_SHA256 = {'utils/scene_builder/table/assets/table.glb': 'cb0ebd8ad6438c1160f095d902bf55415f9d643f8c6990a186a052251fe7951a',
 'utils/building/assets/grid_texture.png': 'e675a0ae7dcca3428fb026b51fc29160477b376f5ab7b7aa6e966f9e0f0e6575'}


def initialization_dependency_identity(site, *, fresh=False):
    """Bind the installed transforms3d used by native euler2quat initialization."""
    distributions = [dist for dist in importlib.metadata.distributions(path=[str(site)])
                     if dist.metadata.get('Name', '').lower().replace('_', '-') == 'transforms3d']
    if len(distributions) != 1:
        raise ValueError('PushT PPO transforms3d metadata is missing or ambiguous')
    dist = distributions[0]
    metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
    if len(metadata) != 1:
        raise ValueError('PushT PPO transforms3d metadata path is ambiguous')
    module = site / 'transforms3d'
    if module.is_symlink() or not module.is_dir() or module.resolve() != module:
        raise ValueError('PushT PPO transforms3d module is missing or linked')
    files = {}
    for path in sorted(module.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('PushT PPO transforms3d contains a symbolic link')
        if path.is_file():
            value = _file(path, module, fresh)
            files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
    if not {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'} <= files.keys():
        raise ValueError('PushT PPO transforms3d source is incomplete')
    return {'transforms3d': {'version': dist.version, 'module_root': str(module), 'files': files,
        'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}}


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official PushT PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'PushT-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('PushT PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('PushT PPO official metadata differs from its fixed revision')
    native_sources = {name: _file(package / name, package, fresh) for name in NATIVE_SHA256}
    if any(native_sources[name]['sha256'] != expected for name, expected in NATIVE_SHA256.items()):
        raise ValueError('PushT PPO native source differs from official ManiSkill 3.0.1')
    robot_assets = {name: _file(package / name, package, fresh) for name in ROBOT_SHA256}
    scene_assets = {name: _file(package / name, package, fresh) for name in SCENE_SHA256}
    for actual, expected in ((robot_assets, ROBOT_SHA256), (scene_assets, SCENE_SHA256)):
        if any(actual[name]['sha256'] != digest for name, digest in expected.items()):
            raise ValueError('PushT PPO robot or scene asset differs from official ManiSkill 3.0.1')
    robot = package / 'assets/robots/panda'
    urdf = _regular(robot / 'panda_stick.urdf', robot)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('PushT PPO PandaStick URDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('PushT PPO PandaStick URDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model_xml.iter('joint')
              if node.get('type') != 'fixed']
    if joints != [(f'panda_joint{i}', 'revolute') for i in range(1, 8)]:
        raise ValueError('PushT PPO requires exactly seven PandaStick arm joints without fingers')
    resources = set()
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('PushT PPO PandaStick resource URI is invalid')
            resources.add(_regular(robot / ref, robot))
    if {path.relative_to(package).as_posix() for path in resources} != set(ROBOT_SHA256) - {
            urdf.relative_to(package).as_posix()}:
        raise ValueError('PushT PPO PandaStick resource binding is incomplete')
    validate_asset_references(resources, robot)
    for name in SCENE_SHA256:
        path = package / name
        validate_asset_references([path], path.parent)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    dependencies = (dependency_identity(package.parent, fresh=fresh)
                    if mode != 'pd_joint_delta_pos' else {})
    return {'schema_version': 'maniskill-official-ppo-pusht-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_assets': robot_assets, 'scene_assets': scene_assets,
            'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies,
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh),
            'position_controller': (position_controller_identity(runtime, fresh=fresh)
                                    if mode == 'pd_ee_delta_pos' else None)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('PushT PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('PushT PPO model, metadata, native source, IK/initialization dependency or scene assets changed')
    return actual
