"""Fixed official dual PandaWristCam PPO publication and execution dependencies."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, _file, _regular
from ..source_replay_assets import validate_asset_references

MODES = {'pd_joint_delta_pos': {'recipe_id': 'maniskill.TwoRobotStackCube-v1.panda_wristcam.panda_wristcam.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 16,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': '96a6f3bc26769f0308054e27dbf2dd5fe83b2f78fbe8f7f5e0b0c62cba8c3ab3',
                        'checkpoint_bytes': 1234082,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': 'ad6ec9174ef77b1fde5a052ba8825dab048f839c4dcf5aa9c2c2b14cab8af5f2',
                        'metadata_bytes': 281507,
                        'metadata_git_blob': 'a91bfe127cc8a4935be676ccb730855691de2505',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                        'controller_class': 'PDJointPosController'}}
NATIVE_SHA256 = {'__init__.py': '35eafdb4f989800edac4909ba8ea5313c917bf9520ddf082db5bc177cf346e74',
 'agents/__init__.py': 'f3b5daf9e68f6db566e8b983d75d75c97481b9191ca131b483fe517646858862',
 'agents/base_agent.py': '64b0c9f45577ef842ae41449af36529e476ad68d26e726de5c9d858496f8824d',
 'agents/controllers/__init__.py': 'b6c776edd5ba6eb4019b9eb709d7541ad14c04d0317bf302a53aaa47957225a6',
 'agents/controllers/base_controller.py': 'a39aa1ec3666ccca4820d0c8c42d3422b266a5a2561c0ca38ab34e42a9d5c249',
 'agents/controllers/pd_joint_pos.py': 'ce05feb05c4370ec2be58c60465082dde15fd97e6398a187a648a5e932a4d58e',
 'agents/multi_agent.py': 'b4523f3af41b52e8574a61392b2c8d97d93f012fed26a13bfd686810623c99e6',
 'agents/registration.py': '853a54bc0b8e38c510c09cc390124835f05c2ea95c8a11c60711469bf0dfdc92',
 'agents/robots/__init__.py': '5f07d5df51a37b92127a44c5dd65f6140422f6e9adb8a6fdfc441e29a843c6e2',
 'agents/robots/panda/__init__.py': '5671492dc98f3018e8fa6941a5f328e5a7182ae77fc2781101c7faeee8ae8129',
 'agents/robots/panda/panda.py': '2a98a2133b49e5a94a83d05019c0ab833ad6767f85ff1bf66265cd9247cb0fda',
 'agents/robots/panda/panda_wristcam.py': '792c3ae7609a03cd987deb42a9ab0718071491a27f6972628c99bab476662b24',
 'agents/utils.py': '7af4a3d05787bbc437986086c1698519461c0905c9413945b86fcc6478bf176e',
 'envs/__init__.py': '60f96db4112b4dc7fdbd29e4679e0443cbd300149f145ac1754634024178be68',
 'envs/sapien_env.py': '459196c275764eaf53ccba8e154e3207036399e54c8bdd45f9e7d0919970464b',
 'envs/scene.py': '2e875f4a053fb5687bee3b7858716be3196bd8d6cae35fbf9ad110b031156fed',
 'envs/tasks/__init__.py': '7875c45eadbc63f408002b008993070ca602b8d1e9033d4c9983df3dadb8ecdb',
 'envs/tasks/tabletop/__init__.py': '0c99a81ba675f725cfb8b52fda667c52a82c3157ad858fe9cd8b29738bde44cc',
 'envs/tasks/tabletop/two_robot_stack_cube.py': '811245f627469b4da1265ee90648421df5c8a1c60331147a48a4a8b917b25d9e',
 'envs/utils/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'envs/utils/randomization/__init__.py': 'ea9f5747dc0d7dde790a7ee5170f38ae78ec2e9dde24969afbddcc617e65fc89',
 'envs/utils/randomization/common.py': '05ee2540bbf93514c7106256849d1f0930c779545f7e07cef3f4c437b73afe7c',
 'envs/utils/randomization/pose.py': 'f4f3e0f90328ac755eddf5787b74fe05162ed04ffc22d718f6b1d657f8e8ea2d',
 'envs/utils/randomization/samplers.py': 'ef75d0bd35420f34caa493125c90d93002a94471d21b746538be9504c4a1f504',
 'render/__init__.py': '532ea1d5bcda9a650ef1054f5420dcb82ba19ee3777b9be8b5a868e3976b006c',
 'render/shaders.py': 'c3d6237b8fb6c83ed9dc2be5b81a98921bb56786107ce9acdf3fd3035b3e79b7',
 'render/version.py': '130d934c2ac8eb4b0bfdc8c4a6bea2b8f1ca28c81332d1685915bf31ebc127fe',
 'sensors/__init__.py': '4d6db09211cddbc747397ba3c620ced88965fc4849744d1ed8c11b819c3b258d',
 'sensors/base_sensor.py': '396b3ae822460c12110e93dd967d93a25e45bc25e007f364d69590afe4367531',
 'sensors/camera.py': 'ebc56b515225a2ecf650160146197c4ee12e2726163a29653ab88466fc09697e',
 'utils/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'utils/building/__init__.py': 'aae088e5660687318b31583f343c98bf61bf33145304bf11e970f86ba898f2a7',
 'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2',
 'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
 'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
 'utils/building/articulation_builder.py': '2df88ceb8166463407bde0a03112dcfd1a424c4a9b244286fbefb2e61cc24d74',
 'utils/building/ground.py': '61a56df7141fb2a1b41918ca59ed28d5eee974fce637e3cdf0540e77375aae05',
 'utils/building/urdf_loader.py': '4ffd74f5e1d3e955bb562f54968a6177e7f18008fd34dbbfb8dd991c04184552',
 'utils/common.py': '2ae6b0332840befccb166858b7e1b54f701e6b37b32fcaefed1973eb71643aae',
 'utils/geometry/__init__.py': 'd31731f80a9a464b3f6b60fe92544f7ef57d0a34ab8bfb88d59aaf6d37372a0a',
 'utils/geometry/rotation_conversions.py': '1a68afa09de99970954433ef651c5e97e44fd46febb0b2d16c561ad954c77eef',
 'utils/gym_utils.py': '66f56909b8b913014fba394c2348e4948d87855ab6a81a89597bfca61a4ef325',
 'utils/registration.py': '5e553c27ed82de4f8807f42819ac4c4cacc4a4a4ffbee23c3d6b91282d146060',
 'utils/sapien_utils.py': 'c88b239e5e182cd622dce9338c4d73ec72dc744cb2e101e0d97f99b87e21b912',
 'utils/scene_builder/__init__.py': 'f632575d0601b983da6d9fc64c8b240f8d7f257df7479653f2389a40e1047f47',
 'utils/scene_builder/scene_builder.py': '1b32e435552634c87e719da7e4ac408377db5837b4ba2e26af6a05f10a26fca4',
 'utils/scene_builder/table/__init__.py': '839aa6ae1e3067b57f3ee2aff9953d455c0d4146d0842b2100522703244bb997',
 'utils/scene_builder/table/scene_builder.py': '251d40544a4cc3cbcdd7a8fb81835a898d165330ce819fcf2a9a7fab6c309d3a',
 'utils/structs/__init__.py': '048b51dd77b4cfac42acc1c011a1f4000015c9ea27b10deaf83254c915226c00',
 'utils/structs/actor.py': 'dacf82803b63928a4317f400adfb7766cb7863d914058acbe226c47c90f28f24',
 'utils/structs/articulation.py': 'fe3fa5782d32f2c1a3674e3b897362c8cc21eea899a583a0a63352cb852743a0',
 'utils/structs/articulation_joint.py': '260d6899bfc35b24ce7b9eceb9dee4790593cdff9c918a7ea263551ab6217ebb',
 'utils/structs/base.py': 'a10eea2dcc544631dacd8add6b4ce241b5210a24227d15b90fc757ef25261593',
 'utils/structs/decorators.py': '2efeb043df3d74e9eb7a8dad07eaa8a439e4781a7f8ec9f5a667d447e398f154',
 'utils/structs/link.py': '1a98bbeb8f6b06d0e8a4e7b08f13a0235e975cd28f08493950f4d32c6c532bcc',
 'utils/structs/pose.py': 'f5578775b35bbd23c8cdcf5384467443a8921ce70120e0495fb06ed5481104f9',
 'utils/structs/render_camera.py': '2b5cacd02212896b0ae4056083d3ff9ead1802560eeb3dcedcddbf3c3e52830c',
 'utils/structs/types.py': '86451c45e986ce7f789e01edecaa9ba6c3f89a08c3960ddb212ca0cf4499e156',
 'utils/wrappers/__init__.py': '41f493c3d44db5012d100cc3d512f1d165e3363212ef054cd882244a42d3e97c',
 'utils/wrappers/flatten.py': 'a85c59d8e3aa59d5de29f73ae82f6ddff2611e8bdf955e3799b11c76783c8cae'}
ROBOT_SHA256 = {'assets/robots/panda/franka_description/meshes/collision/hand.stl': '94493e94f30fe940f2c8ca2f155c3bbe67bbff406d3edf5e261670d2f0f6e2ed',
 'assets/robots/panda/franka_description/meshes/collision/link0.stl': 'dfc6d94330de8ddb005b311bfdba9f3b8e1aa7c256b71592ee7ff32cb9a9a5aa',
 'assets/robots/panda/franka_description/meshes/collision/link1.stl': 'e41a39a94108fcf56aacff603fc91ec80541f4c1af17b51a0de5617f5566e6d2',
 'assets/robots/panda/franka_description/meshes/collision/link2.stl': '370f7605a0fae3529db169ded50f52f171024aa792d4d773bc84197301f6a039',
 'assets/robots/panda/franka_description/meshes/collision/link3.stl': '0a8d638b9349c6c0eefc4e888636ac4838c4b27170f18a51699321118af709c1',
 'assets/robots/panda/franka_description/meshes/collision/link4.stl': '0180ebb5772ec9840cb049750cffb29a9ddc90311752a16ea34757782ef9e48d',
 'assets/robots/panda/franka_description/meshes/collision/link5.stl': 'dd17e688c7870e722283525879643d53a74c0024d328b0e14b034b54c8b6c31a',
 'assets/robots/panda/franka_description/meshes/collision/link6.stl': '20b768e99a0e0440b5754dcca108016434e57937cc356acd9c352ccd3cb27f77',
 'assets/robots/panda/franka_description/meshes/collision/link7.stl': '92ac6afcf7574c034d3170d8a68e95ac9048ab9d0dd5bbd8311b86e551b9ab1c',
 'assets/robots/panda/franka_description/meshes/visual/finger.glb': '0a71d057c0afb3e8587129539ec4161b726cf55dcb8935c4e6094f2b13558ed3',
 'assets/robots/panda/franka_description/meshes/visual/hand.glb': '3c2de5514714f7f8232a51b008eadb2eb421d290bfdc7341e5a12887cb70b661',
 'assets/robots/panda/franka_description/meshes/visual/link0.glb': '672626c2bbf38cd2ea28837e5dafdc2f264959761200177e9e256d532b9be4f9',
 'assets/robots/panda/franka_description/meshes/visual/link1.glb': '8376fac9a80cd04767a3749a723a68809c5b85fe34110f056e83b9c984c1f052',
 'assets/robots/panda/franka_description/meshes/visual/link2.glb': 'bbab9909c2b0572d256cd60e6a9c1b63ca9b55047ac3da7124a99b8b1fe6b8fc',
 'assets/robots/panda/franka_description/meshes/visual/link3.glb': 'f904d2d91255086a5706ca9c039cac62de4b7877b4a91b8ef387f461b9fa915b',
 'assets/robots/panda/franka_description/meshes/visual/link4.glb': '3e301a20f05f81d007741c2f8e199452a705ec4a489b729ff389ef14769c2283',
 'assets/robots/panda/franka_description/meshes/visual/link5.glb': '80d620e7d92b38a90a9ff2536e2d278cf2d0fa665f6bf4982e7069589b5cbb02',
 'assets/robots/panda/franka_description/meshes/visual/link6.glb': '20f04024218fdafdf41926143e9038b970e27f0c84f574d34c2dd05df6a7a74f',
 'assets/robots/panda/franka_description/meshes/visual/link7.glb': 'a207703b9d6d28c186949619e5c424072ee8331b8d51d6256ace975816a94a15',
 'assets/robots/panda/panda_v3.urdf': 'd040277352476639950e2ddce1dff8a1c0e95df470e5e9ed186cd01c468fa412',
 'assets/robots/panda/realsense2_description/meshes/d415.stl': '5ffbe0d4b4ffee3133b4b55b1fa68c053e46d186f4a4d2b4c0174a89f423481c'}
SCENE_SHA256 = {'utils/scene_builder/table/assets/table.glb': 'cb0ebd8ad6438c1160f095d902bf55415f9d643f8c6990a186a052251fe7951a',
 'utils/building/assets/grid_texture.png': 'e675a0ae7dcca3428fb026b51fc29160477b376f5ab7b7aa6e966f9e0f0e6575'}


def initialization_dependency_identity(site, *, fresh=False):
    """Bind the installed transforms3d used by native euler2quat initialization."""
    distributions = [dist for dist in importlib.metadata.distributions(path=[str(site)])
                     if dist.metadata.get('Name', '').lower().replace('_', '-') == 'transforms3d']
    if len(distributions) != 1:
        raise ValueError('TwoRobotStackCube PPO transforms3d metadata is missing or ambiguous')
    dist = distributions[0]
    metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
    if len(metadata) != 1:
        raise ValueError('TwoRobotStackCube PPO transforms3d metadata path is ambiguous')
    module = site / 'transforms3d'
    if module.is_symlink() or not module.is_dir() or module.resolve() != module:
        raise ValueError('TwoRobotStackCube PPO transforms3d module is missing or linked')
    files = {}
    for path in sorted(module.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('TwoRobotStackCube PPO transforms3d contains a symbolic link')
        if path.is_file():
            value = _file(path, module, fresh)
            files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
    if not {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'} <= files.keys():
        raise ValueError('TwoRobotStackCube PPO transforms3d source is incomplete')
    return {'transforms3d': {'version': dist.version, 'module_root': str(module), 'files': files,
        'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}}


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official TwoRobotStackCube PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'TwoRobotStackCube-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('TwoRobotStackCube PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('TwoRobotStackCube PPO official metadata differs from its fixed revision')
    native_sources = {name: _file(package / name, package, fresh) for name in NATIVE_SHA256}
    if any(native_sources[name]['sha256'] != expected for name, expected in NATIVE_SHA256.items()):
        raise ValueError('TwoRobotStackCube PPO native source differs from official ManiSkill 3.0.1')
    robot_assets = {name: _file(package / name, package, fresh) for name in ROBOT_SHA256}
    scene_assets = {name: _file(package / name, package, fresh) for name in SCENE_SHA256}
    for actual, expected in ((robot_assets, ROBOT_SHA256), (scene_assets, SCENE_SHA256)):
        if any(actual[name]['sha256'] != digest for name, digest in expected.items()):
            raise ValueError('TwoRobotStackCube PPO robot or scene asset differs from official ManiSkill 3.0.1')
    robot = package / 'assets/robots/panda'
    urdf = _regular(robot / 'panda_v3.urdf', robot)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('TwoRobotStackCube PPO PandaWristCam URDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('TwoRobotStackCube PPO PandaWristCam URDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model_xml.iter('joint')
              if node.get('type') != 'fixed']
    if joints != ([(f'panda_joint{i}', 'revolute') for i in range(1, 8)]
                  + [(f'panda_finger_joint{i}', 'prismatic') for i in (1, 2)]):
        raise ValueError('TwoRobotStackCube PPO requires seven arm and two finger joints per PandaWristCam')
    resources = set()
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('TwoRobotStackCube PPO PandaWristCam resource URI is invalid')
            resources.add(_regular(robot / ref, robot))
    if {path.relative_to(package).as_posix() for path in resources} != set(ROBOT_SHA256) - {
            urdf.relative_to(package).as_posix()}:
        raise ValueError('TwoRobotStackCube PPO PandaWristCam resource binding is incomplete')
    validate_asset_references(resources, robot)
    for name in SCENE_SHA256:
        path = package / name
        validate_asset_references([path], path.parent)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    return {'schema_version': 'maniskill-official-ppo-two-robot-stack-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_assets': robot_assets, 'scene_assets': scene_assets,
            'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'robot_uids': ['panda_wristcam', 'panda_wristcam'],
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('TwoRobotStackCube PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('TwoRobotStackCube PPO model, metadata, native source, initialization dependency or scene assets changed')
    return actual
